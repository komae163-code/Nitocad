"""
DeepSeek-based parameter extraction from natural language descriptions.

This restores the actual "LLM as brain" architecture that smart_parser.py
quietly abandoned, smart_parser.py is pure regex/keyword matching, no
language model involved at all, despite the project's own stated design
principle (LLM parses intent, deterministic templates do the geometry).
This module is real LLM parsing; the templates and validator remain
exactly as before, untouched, still doing all the actual geometry work.

UNVERIFIED IN THIS ENVIRONMENT: no internet access and no DeepSeek API
key available here, so this has not been run against the real API. It's
written against DeepSeek's current, documented OpenAI-compatible API
(base_url="https://api.deepseek.com", model="deepseek-v4-flash" or
"deepseek-v4-pro", current as of this build, DeepSeek has changed model
names before, see the note in api-docs.deepseek.com if this stops
working). Test with a real key before trusting this in production.
"""

import hashlib
import json
import re

from config import settings
from logging_config import get_logger
from smart_parser import ParsedParameters, parse_description as regex_fallback_parse
from exceptions import ParseError
from freeform_validation import VALIDATOR_VERSION, needs_ai_parser, validate_llm_response
import db

logger = get_logger(__name__)

# eval_geometry.py sets this to count tokens per build. It is called with the API response's `usage`
# object (or None). Nothing else uses it, and an error inside it never reaches the parse.
USAGE_HOOK = None


from domain_packs import prompt_section as _pack_prompt_section
from feature_tree import DSL_HELP

PROMPT_VERSION = "freeform-fidelity-v3-civil1+aero1+automotive-v1+arch5"

SYSTEM_PROMPT = """You are a CAD parameter extraction system. Parse natural language descriptions of mechanical parts into structured JSON.

Choose exactly one part_type from this list, and extract only the parameters relevant to it:

- motor_mount: motor_size_mm, thickness_mm, hole_diameter_mm, fillet_radius_mm
- l_bracket: width_mm, height_mm, depth_mm, thickness_mm, hole_count, hole_diameter_mm, fillet_radius_mm
- flat_plate: length_mm, width_mm, thickness_mm, hole_pattern ("rectangular"|"circular"), hole_count_x, hole_count_y, hole_diameter_mm, corner_fillet_mm
- simple_box: length_mm, width_mm, height_mm, wall_thickness_mm, hollow (bool: true for an enclosure, a box with walls or an open-top box, false for a solid block)
- shaft: diameter_mm, length_mm, chamfer_mm, keyway_width_mm, keyway_depth_mm
- bearing: inner_diameter_mm, outer_diameter_mm, width_mm
- spacer: outer_diameter_mm, inner_diameter_mm, length_mm
- washer: outer_diameter_mm, inner_diameter_mm, thickness_mm
- sphere: diameter_mm
- gear: module, teeth, thickness_mm, bore_diameter_mm, pressure_angle
- pulley: outer_diameter_mm, belt_width_mm, bore_diameter_mm, thickness_mm, groove_depth_mm
- sprocket: teeth, chain_pitch_mm, thickness_mm, bore_diameter_mm
- structural_beam: beam_type ("i_beam"|"channel"), height_mm, width_mm, length_mm, thickness_mm
- angle: leg1_mm, leg2_mm, thickness_mm, length_mm
- tube: outer_diameter_mm, wall_thickness_mm, length_mm, shape ("round"|"square"|"rectangular")
- pipe_fitting: fitting_type ("pipe"|"elbow"|"tee"), outer_diameter_mm, wall_thickness_mm, length_mm, angle_deg
- flange: outer_diameter_mm, inner_diameter_mm, thickness_mm, hole_count, hole_diameter_mm, bolt_circle_mm
- hinge: length_mm, width_mm, thickness_mm, knuckle_count, pin_diameter_mm
- cam: base_radius_mm, lift_mm, thickness_mm, bore_diameter_mm, lift_profile ("simple"|"harmonic"|"cycloidal")
- hex_standoff: across_flats_mm, inner_diameter_mm, length_mm
- hex_bolt: size (e.g. "M8"), length_mm (shank length under the head). Standard ISO 4017; dimensions come from the standard, so give only the size and length
- socket_cap_screw: size (e.g. "M6"), length_mm. Standard ISO 4762
- hex_nut: size (e.g. "M10"). Standard ISO 4032
- fastener: standard ("ISO_4762"|"ISO_4017"|"ISO_4032"|"ISO_7089"), size (e.g. "M8"), length_mm (screws only)
- std_bearing: designation (ISO 15 number, e.g. "6205"); optional seals (true for a sealed -2RS look), detail ("detailed" has balls and a cage, the default)
- pillow_block: split housing for ball bearings. designation (e.g. "6205") or bearing_outer_diameter_mm, bearing_width_mm, shaft_diameter_mm; seats (1 or 2); optional mount_bolt_diameter_mm, cap_bolt_diameter_mm
- key: shaft_diameter_mm, length_mm, form ("A"|"B")
- asme_flange: standard ("ASME_B16_5_150"), nps (string e.g. "4"), flange_type ("slip_on"|"blind")
- o_ring: inner_diameter_mm, cross_section_mm (standard series)
- building: floors (1-4), bedrooms, master_bedroom (0|1), bathrooms, toilets, dining_room (0|1), study (0|1), store (0|1), width_mm, depth_mm (omit both to size automatically), floor_height_mm, roof_type ("gable"|"flat") - for a house or small building from its rooms; all values are plain numbers
- feature_tree: features (a list; see FEATURE TREE below) - a validated multi-feature part
- t_bracket: length_mm, cap_width_mm, stem_height_mm, thickness_mm, hole_count, hole_diameter_mm, fillet_radius_mm
- channel_bracket: length_mm, width_mm, height_mm, wall_thickness_mm, mount_hole_count, mount_hole_diameter_mm
- connecting_rod: center_distance_mm, big_end_diameter_mm, small_end_diameter_mm, thickness_mm
- crankshaft: num_throws, stroke_mm, main_journal_diameter_mm, main_journal_length_mm, rod_journal_diameter_mm, rod_journal_length_mm, web_thickness_mm, nose_diameter_mm, nose_length_mm, flange_diameter_mm, flange_length_mm
- airfoil_wing: naca (4-digit string e.g. "2412"), root_chord_mm, tip_chord_mm, span_mm (semi-span), sweep_deg, both_halves (bool)
- wing_rib: naca, chord_mm, thickness_mm, lightening_hole_count, lightening_hole_ratio, spar_positions (chord fractions), spar_slot_width_mm
- wing_spar: length_mm, height_mm, flange_width_mm, flange_thickness_mm, web_thickness_mm
- attachment_lug: width_mm, length_mm, thickness_mm, hole_diameter_mm
- fuselage: length_mm, diameter_mm, nose_ratio, tail_ratio, tail_end_diameter_mm
- tail_surface: orientation ("horizontal"|"vertical"), naca, root_chord_mm, tip_chord_mm, span_mm, sweep_deg
- turbofan_engine: fan_diameter_mm, length_mm, hub_ratio, core_ratio, fan_blades, compressor_stages, turbine_stages, blades_per_row
- jet_aircraft: fuselage_length_mm, fuselage_diameter_mm, wing_span_mm, wing_root_chord_mm, wing_tip_chord_mm, wing_sweep_deg, wing_x_ratio, wing_z_ratio, htail_span_mm, vtail_height_mm, tail_x_ratio, engines (0|2|4), engine_fan_diameter_mm, engine_span_ratio, airfoil_kappa (0.87 conventional, 0.95 supercritical)
- fuselage_frame: outer_diameter_mm, ring_width_mm, thickness_mm, lightening_hole_count, lightening_hole_diameter_mm, flange_height_mm
- road_segment: length_mm, lane_width_mm, lane_count, shoulder_width_mm, pavement_thickness_mm, crossfall_percent, shoulder_crossfall_percent, has_kerbs (bool), kerb_width_mm, kerb_height_mm
- box_culvert: clear_width_mm, clear_height_mm, length_mm, wall_thickness_mm, slab_thickness_mm, barrel_count
- retaining_wall: length_mm, stem_height_mm, stem_thickness_base_mm, stem_thickness_top_mm, base_width_mm, base_thickness_mm, toe_length_mm
- pcb_board: description (a printed circuit board, described by what it does. Copy the person's own words, joined with ' | ' when later messages change it. Never invent voltages, parts or sizes)
- enclosure: board (library id: rpi5, rpi4b, rpi3bplus, rpizero2w, pico, uno-r3, uno-r4, leonardo, mega2560, nano, nano-every, mkr, esp32-devkitc, esp32-devkit-v1, nodemcu-v3, xiao, teensy40, teensy41, blackpill, feather, d1-mini, or "none" for an empty case), board_rotation_deg (0|90|180|270), part ("both"|"case"|"lid"), wall_mm, floor_mm, corner_radius_mm, side_clearance_mm, top_clearance_mm, standoff_height_mm, lid_style ("screw"|"slip"), lid_thickness_mm, lip_height_mm, lip_clearance_mm, lid_screw_diameter_mm, ports ("default"|"all"|"none"|list of that board's port ids), port_margin_mm, vent_walls (list from "N","E","S","W","lid"), vent_slot_width_mm, vent_gap_mm, cutouts (list of {wall: "N"|"E"|"S"|"W"|"lid", shape: "rect"|"circle", cx, z, w, h, d, label}), inner_length_mm, inner_width_mm, inner_height_mm (only with board "none" or auto_size false)
- shipping_crate: machine_length_mm, machine_width_mm, machine_height_mm (the machine as it will stand in the crate), mass_kg (always required from the user: a model carries no material)
- freeform: for anything irregular/organic/custom-profile that doesn't match a template above. operation ("revolve"|"sweep"|"loft"), profile_points (list of [x,y] mm pairs tracing the 2D cross-section/profile in order - this is the actual shape), revolve_axis ("X"|"Y", for revolve), revolve_angle_deg (default 360, for revolve), path_points (list of [x,y,z] mm points, for sweep), profiles (list of {"points":[[x,y],...],"z":number}, for loft)

FREEFORM FIDELITY RULES (requirements, not suggestions):
- All coordinates are in millimetres. Preserve every stated dimension and geometric relationship exactly; never replace a described curved or concave edge with a straight shortcut or a triangle.
- Trace the outline ONCE, in order, as a simple closed polygon: no self-intersections, and do NOT repeat the first point at the end (the shape closes automatically).
- Any curved, concave, convex or organic edge MUST be sampled with at least 8 profile points distributed along the whole outline, dense where the curvature is strongest.
- Preserve concave versus convex. An edge that "curves inward" or is "concave" must produce at least one turn opposite to the polygon's overall winding; an entirely convex polygon is wrong.
- Sharp corners stay sharp; do not invent fillets, holes or dimensions that were not stated.
- sweep: the profile lies in the XY plane. path_points are [x, 0, z] and y MUST be 0. A flat plate of thickness t is a path [[0,0,0],[0,0,t]].
- loft: return at least two entries in `profiles`, each {"points": [[x,y],...], "z": number}, with distinct z. Do not use profile_points for a loft.
- revolve: profile_points lie on one side of the axis (all x >= 0 for axis "Y"). x is the RADIUS, so a 30mm diameter needs x = 15. Use `revolve_angle_deg`.

Worked examples (illustrative shapes, not to be copied):
1. "Tapered bracket arm, 60mm long and 20mm tall, top edge concave, 4mm thick" ->
{"part_type":"freeform","parameters":{"operation":"sweep","profile_points":[[0,0],[60,0],[60,12],[50,9],[40,7],[30,6],[20,7],[10,11],[0,20]],"path_points":[[0,0,0],[0,0,4]]},"material":null,"operations":[],"confidence":0.8}
2. "Vase 80mm tall and 40mm wide with a narrower neck" ->
{"part_type":"freeform","parameters":{"operation":"revolve","revolve_axis":"Y","revolve_angle_deg":360,"profile_points":[[0,0],[20,0],[19,20],[15,40],[10,60],[9,70],[10,80],[0,80]]},"material":null,"operations":[],"confidence":0.8}
3. "Loft from a 30mm square base to a 10mm square top, 25mm tall" ->
{"part_type":"freeform","parameters":{"operation":"loft","profiles":[{"points":[[-15,-15],[15,-15],[15,15],[-15,15]],"z":0},{"points":[[-5,-5],[5,-5],[5,5],[-5,5]],"z":25}]},"material":null,"operations":[],"confidence":0.8}

ENCLOSURE RULES: for a case or box for a dev board (Raspberry Pi, Arduino, ESP32, Pico and the other ids above) return part_type "enclosure" with the board id and only the options the person asked for; the layout code sizes the case, places standoffs and cuts the ports. For an empty box with no board use simple_box instead. Do not invent a board id that is not in the list: ask which board they mean.

SHIPPING CRATE RULES: for a crate, shipping box or export crate for a machine, return part_type "shipping_crate" with the machine's three dimensions and its mass. If the user gives no mass, ask for it: do not invent one. The crate is a preliminary pre-design, not a fabrication drawing or a lifting plan.

PCB RULES: for a circuit board, return part_type "pcb_board" with only the description. The pcb planner chooses circuit blocks and checks the design, so do not put dimensions or components in parameters.

CIVIL RULES: road_segment, box_culvert and retaining_wall are usually described in metres. Every _mm parameter must still be in millimetres, so 3.5 m is 3500 and a 50 m road is length_mm 50000. lane_count and barrel_count are whole numbers. Never claim a civil element meets a design code.

If the description doesn't clearly match any of these, set part_type to "unknown" and confidence to 0.0.
If a parameter isn't mentioned, omit it (the template applies its own default), don't guess a specific value for something the description didn't say.

Also extract, if mentioned:
- material: one of aluminum_6061, aluminum_6063, aluminum_7075, steel_1018, steel_4140, stainless_304, stainless_316, brass_c360, copper_c110, bronze_phosphor, titanium_ti6al4v, plastic_abs, plastic_pla, plastic_nylon, plastic_delrin, wood_plywood, wood_mdf
- operations: a list of {"type": "fillet"|"chamfer"|"shell", ...} for any fillet/chamfer/shell mentioned that isn't already a named parameter above

Respond with ONLY valid JSON, no markdown fences, no explanation, in this exact shape:
{
  "part_type": "...",
  "parameters": { ... },
  "material": "..." or null,
  "operations": [...],
  "confidence": 0.0-1.0
}"""


# Domain-pack part types (generated from each pack's parameter specs, so the
# prompt can never list a parameter the template does not accept). Inserted
# just before the freeform entry; PROMPT_VERSION above is part of the parse
# cache key, so changing this section requires bumping it.
SYSTEM_PROMPT = SYSTEM_PROMPT.replace("- freeform:", _pack_prompt_section() + "\n- freeform:", 1)

# Multi-feature parts (holes + patterns + pockets, several bodies, wings, walls with
# openings) are better expressed as a feature tree than as one freeform operation.
# DSL_HELP is generated from the same module that validates the response, so the prompt
# and the validator cannot drift apart.
_FEATURE_TREE_PROMPT = (
    "\n\nFEATURE TREE (use it instead of freeform whenever the part needs more than one feature: holes, "
    "patterns, pockets, several bodies, mirrored or revolved sections; keep freeform for a single organic "
    "outline). Return part_type \"feature_tree\" with parameters {\"features\": [...]}. " + DSL_HELP + "\n"
)
_ANCHOR = "\n\nIf the description doesn't clearly match any of these"
if _ANCHOR in SYSTEM_PROMPT:
    SYSTEM_PROMPT = SYSTEM_PROMPT.replace(_ANCHOR, _FEATURE_TREE_PROMPT + _ANCHOR, 1)
else:  # never silently ship a prompt that omits the advertised part type
    SYSTEM_PROMPT += _FEATURE_TREE_PROMPT


def _normalize_description(description: str) -> str:
    return re.sub(r"\s+", " ", description.strip()).casefold()


def _cache_key(description: str, model: str) -> str:
    payload = f"{_normalize_description(description)}\n{model}\n{PROMPT_VERSION}\n{VALIDATOR_VERSION}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _parse_hash(data: dict) -> str:
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _make_result(
    data: dict,
    *,
    parser: str,
    model: str,
    retry_count: int = 0,
    warnings: list[str] | None = None,
) -> ParsedParameters:
    params = data.get("parameters", {})
    # `data` has already passed validate_llm_response before this function.
    result_for_hash = {
        "part_type": data.get("part_type", "unknown"),
        "parameters": params,
        "material": data.get("material"),
        "operations": data.get("operations", []),
        "confidence": data.get("confidence", 0.5),
    }
    return ParsedParameters(
        part_type=data.get("part_type", "unknown"),
        parameters=params,
        material=data.get("material"),
        operations=data.get("operations", []),
        assembly_parts=[],
        confidence=data.get("confidence", 0.5),
        warnings=warnings or [],
        parser=parser,
        model=model,
        prompt_version=PROMPT_VERSION,
        retry_count=retry_count,
        parse_hash=_parse_hash(result_for_hash),
    )


def _call_deepseek(
    client,
    model: str,
    description: str,
    failure_feedback: list[str] | None = None,
) -> dict:
    user_content = description
    if failure_feedback:
        user_content += (
            "\n\nThe previous parse was rejected by deterministic CAD validation. "
            "Fix these exact failures and return the complete JSON again:\n- "
            + "\n- ".join(failure_feedback)
        )

    response = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
        temperature=0.0,
        response_format={"type": "json_object"},
        extra_body={"thinking": {"type": "disabled"}},
    )

    if USAGE_HOOK is not None:
        try:
            USAGE_HOOK(getattr(response, "usage", None))
        except Exception:  # noqa: BLE001 - counting tokens must never fail a parse
            pass

    raw_text = response.choices[0].message.content.strip()
    if raw_text.startswith("```"):
        raw_text = raw_text.strip("`")
        if raw_text.startswith("json"):
            raw_text = raw_text[4:].strip()
    return json.loads(raw_text)


def _regex_result(
    description: str,
    *,
    parser: str,
    model: str | None,
    retry_count: int = 0,
    warning: str | None = None,
) -> ParsedParameters:
    """Regex parse with explicit provenance. `parser` is "regex" when the
    caller chose it, "regex_fallback" when DeepSeek was attempted and failed."""
    result = regex_fallback_parse(description)
    result.parser = parser
    result.model = model
    result.prompt_version = PROMPT_VERSION
    result.retry_count = retry_count
    result.parse_hash = _parse_hash({
        "part_type": result.part_type,
        "parameters": result.parameters,
        "material": result.material,
        "operations": result.operations,
        "confidence": result.confidence,
    })
    if warning:
        result.warnings.append(warning)
    return result


def _fallback_after_failure(description: str, model: str, reason: str) -> ParsedParameters:
    """DeepSeek was unreachable/unusable. Template parts can still be parsed by
    regex, but a freeform shape cannot: regex has no way to read a custom
    outline and would silently substitute an unrelated default shape."""
    result = _regex_result(
        description, parser="regex_fallback", model=model, retry_count=2,
        warning=f"AI parser unavailable ({reason}); regex fallback used",
    )
    if result.part_type == "freeform" or needs_ai_parser(description):
        raise ParseError(
            "This looks like a custom shape, which needs the AI parser, and it is "
            "temporarily unavailable. Please try again in a moment.",
            details={"parser": "regex_fallback", "model": model,
                     "prompt_version": PROMPT_VERSION, "retry_count": 2},
        )
    return result


def parse_with_deepseek(
    description: str,
    api_key: str,
    model: str = "deepseek-v4-flash",
) -> ParsedParameters:
    """
    Parse with DeepSeek, then apply deterministic schema/fidelity gates.

    - A validated parse is cached by normalized description + model + prompt
      version + validator version, so an identical prompt returns the
      identical part. Rejected output is never cached.
    - Output that fails the gate is retried once with the exact failures fed
      back. If a freeform parse still fails, ParseError is raised (422, with
      the reasons) rather than building a shape that contradicts the request.
    - Transport/JSON failures fall back to regex for template parts only.
    """
    key = _cache_key(description, model)

    try:
        cached = db.get_parse_cache(key)
    except Exception as exc:  # noqa: BLE001 - a cache problem must never block a parse
        logger.warning("parse cache read failed: %s", exc)
        cached = None
    if cached:
        logger.info("DeepSeek parse cache hit", extra={"parse_hash": cached.get("parse_hash")})
        return _make_result(
            cached,
            parser="cache",
            model=model,
            retry_count=int(cached.get("retry_count", 0)),
            warnings=list(cached.get("warnings", [])),
        )

    try:
        from openai import OpenAI

        client = OpenAI(
            api_key=api_key,
            base_url=settings.DEEPSEEK_BASE_URL,
            timeout=settings.DEEPSEEK_TIMEOUT_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("DeepSeek setup error: %s", exc)
        return _fallback_after_failure(description, model, f"setup failed: {exc}")

    last_errors: list[str] = []
    fidelity_failure = False
    for attempt in range(2):
        try:
            data = _call_deepseek(
                client, model, description,
                failure_feedback=last_errors if attempt else None,
            )
        except Exception as exc:  # noqa: BLE001 - network, timeout, bad JSON
            last_errors = [f"DeepSeek response/API error: {exc}"]
            fidelity_failure = False
            logger.warning("DeepSeek attempt %s failed: %s", attempt + 1, exc)
            continue

        validated, errors = validate_llm_response(data, description)
        if validated is None:
            last_errors = errors
            fidelity_failure = isinstance(data, dict) and data.get("part_type") in ("freeform", "feature_tree")
            logger.warning("DeepSeek parse rejected (attempt %s): %s", attempt + 1, errors)
            continue

        result = _make_result(
            validated,
            parser="deepseek",
            model=model,
            retry_count=attempt,
            warnings=[f"Fidelity retry {attempt} applied"] if attempt else [],
        )
        try:
            db.put_parse_cache(
                key,
                description=description,
                model=model,
                prompt_version=PROMPT_VERSION,
                result=validated | {
                    "retry_count": attempt,
                    "warnings": result.warnings,
                    "parse_hash": result.parse_hash,
                },
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("parse cache write failed: %s", exc)
        return result

    if fidelity_failure:
        raise ParseError(
            "The AI could not produce geometry that matches your description ("
            + "; ".join(last_errors[:3])
            + "). Try stating the key dimensions and which edges are curved.",
            details={"parser": "deepseek", "model": model,
                     "prompt_version": PROMPT_VERSION, "retry_count": 2,
                     "fidelity_errors": last_errors},
        )
    return _fallback_after_failure(description, model, "; ".join(last_errors)[:200])


def parse_description(
    description: str,
    use_deepseek: bool | None = None,
    api_key: str | None = None,
    model: str = "deepseek-v4-flash",
) -> ParsedParameters:
    """Drop-in parser with explicit LLM/cache/regex provenance."""
    resolved_key = api_key or settings.DEEPSEEK_API_KEY
    # A circuit board is planned by the pcb pack (which checks the circuit), not by this parser, so a
    # board request never needs the model here: it is deterministic, free, and cannot be mislabelled
    # as a flat plate. See pcb/intent.py and cad_templates/pcb.py.
    from pcb.intent import is_pcb_request
    if is_pcb_request(description):
        return _regex_result(description, parser="regex", model=None)
    if use_deepseek is not False and resolved_key:
        return parse_with_deepseek(description, resolved_key, model=model)
    # Regex was the deliberate choice (opted out, or no key configured).
    result = _regex_result(description, parser="regex", model=None)
    if needs_ai_parser(description):
        result.warnings.append(
            "Your description mentions curved or custom geometry, which the rule-based "
            "parser cannot model; the result may not match. Use the AI parser for this shape."
        )
    return result
