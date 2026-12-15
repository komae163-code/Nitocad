"""Ready-made workflow definitions. Each is plain data; a run may also send its own definition."""
from __future__ import annotations

from copy import deepcopy
from typing import Any

TEMPLATES: dict[str, dict[str, Any]] = {
    # The first milestone: check an assembly, measure it, test it against requirements, then wait for a person.
    # Run inputs: spec (the assembly spec), and checks (see ASSERT) that name your own requirements.
    "assembly_review_v1": {
        "id": "assembly_review", "version": 1, "name": "Assembly review",
        "tasks": [
            {"id": "resolve", "type": "ASSEMBLY_ANALYZE", "title": "Resolve placements and mates",
             "params": {"spec": "${inputs.spec}"}},
            {"id": "measure", "type": "ASSEMBLY_DEEP_ANALYSIS", "title": "Measure clearances and stack-up",
             "depends_on": ["resolve"], "max_attempts": 2, "timeout_seconds": 600,
             "params": {"spec": "${inputs.spec}", "sweep": "${inputs.sweep}", "stack_up": "${inputs.stack_up}", "load_case": "${inputs.load_case}"}},
            {"id": "verify", "type": "ASSERT", "title": "Test results against requirements",
             "depends_on": ["measure"], "params": {"source": "${tasks.measure.outputs.result}", "checks": "${inputs.checks}"}},
            {"id": "release_review", "type": "APPROVAL_GATE", "title": "Engineer review", "depends_on": ["verify"]},
        ],
    },
    # Generate one or more parts, then check them. Parts run in parallel.
    "generate_and_check_v1": {
        "id": "generate_and_check", "version": 1, "name": "Generate and check",
        "tasks": [
            {"id": "generate_a", "type": "CAD_GENERATE", "title": "Generate part A", "params": {"description": "${inputs.description_a}"}},
            {"id": "generate_b", "type": "CAD_GENERATE", "title": "Generate part B", "params": {"description": "${inputs.description_b}"}},
            {"id": "verify_a", "type": "ASSERT", "title": "Check part A", "depends_on": ["generate_a"],
             "params": {"source": "${tasks.generate_a.outputs.result}", "checks": "${inputs.checks_a}"}},
            {"id": "verify_b", "type": "ASSERT", "title": "Check part B", "depends_on": ["generate_b"],
             "params": {"source": "${tasks.generate_b.outputs.result}", "checks": "${inputs.checks_b}"}},
            {"id": "review", "type": "APPROVAL_GATE", "title": "Engineer review", "depends_on": ["verify_a", "verify_b"]},
        ],
    },
    # Generate a part with its drawings, check the files, run a stress analysis, test the numbers, wait for a person.
    # Run inputs: description, material, supports, loads, checks (see ASSERT; e.g. summary.maxVonMisesMpa le 150) and, if you
    # name stress requirements, declare them with the run. The three file requirements below are declared by the workflow.
    "part_study_v1": {
        "id": "part_study", "version": 1, "name": "Part with drawings and stress check",
        "requirements": [{"id": "R-STEP", "text": "A complete STEP model was produced"},
                         {"id": "R-DWG-PDF", "text": "A complete PDF drawing was produced"},
                         {"id": "R-DWG-DXF", "text": "A complete DXF drawing was produced"}],
        "tasks": [
            {"id": "generate", "type": "CAD_GENERATE", "title": "Generate the part and drawings", "timeout_seconds": 600,
             "params": {"description": "${inputs.description}", "formats": ["step", "pdf", "dxf"]}},
            {"id": "files", "type": "FILE_CHECK", "title": "Check the model and drawing files", "depends_on": ["generate"],
             "params": {"files": [{"requirement": "R-STEP", "kind": "step", "path": "${tasks.generate.outputs.result.step_file}"},
                                  {"requirement": "R-DWG-PDF", "kind": "pdf", "path": "${tasks.generate.outputs.result.pdf_file}"},
                                  {"requirement": "R-DWG-DXF", "kind": "dxf", "path": "${tasks.generate.outputs.result.dxf_file}"}]}},
            {"id": "stress", "type": "FEA_STATIC", "title": "Stress analysis", "depends_on": ["generate"], "timeout_seconds": 900,
             "params": {"step_file": "${tasks.generate.outputs.result.step_file}", "material": "${inputs.material}",
                        "supports": "${inputs.supports}", "loads": "${inputs.loads}", "mesh": "${inputs.mesh}"}},
            {"id": "verify", "type": "ASSERT", "title": "Test the stress results against requirements", "depends_on": ["stress"],
             "params": {"source": "${tasks.stress.outputs.result}", "checks": "${inputs.checks}"}},
            {"id": "review", "type": "APPROVAL_GATE", "title": "Engineer review", "depends_on": ["files", "verify"]},
        ],
    },
    # One sentence in, a checked mechanical assembly out: an AI plans the parts, arithmetic gates the plan, the assembly is built and
    # MEASURED, the files are checked, a delivery package is bundled, and a person approves. Only description is required.
    # Nothing here sets a limit of its own: every test is "zero interferences", "everything checked", "no floating parts", "has a BOM".
    "mechanical_assembly_v1": {
        "id": "mechanical_assembly", "version": 1, "name": "Mechanical assembly from a description",
        "requirements": [
            {"id": "R-PLAN", "text": "The parts plan is complete and passed the overlap and placement gate"},
            {"id": "R-NO-INTERFERENCE", "text": "No two parts overlap in the built solids"},
            {"id": "R-FULLY-CHECKED", "text": "Every pair of parts could be checked for overlap"},
            {"id": "R-CONNECTED", "text": "No part floats free of the rest of the assembly"},
            {"id": "R-BOM", "text": "A bill of materials was produced"},
            {"id": "R-STEP", "text": "A complete STEP model was produced"},
            {"id": "R-DWG-PDF", "text": "A complete PDF drawing was produced"},
            {"id": "R-DWG-DXF", "text": "A complete DXF drawing was produced"},
            {"id": "R-PACKAGE", "text": "The delivery package is complete"},
        ],
        "tasks": [
            {"id": "plan", "type": "ASSEMBLY_PLAN", "title": "Plan the parts", "timeout_seconds": 300,
             "params": {"description": "${inputs.description}", "requirement": "R-PLAN"}},
            {"id": "gate", "type": "ASSEMBLY_GATE", "title": "Check the plan before anything is built", "depends_on": ["plan"],
             "params": {"spec": "${tasks.plan.outputs.result.spec}"}},
            {"id": "build", "type": "ASSEMBLY_BUILD", "title": "Build and measure the assembly", "depends_on": ["plan", "gate"], "timeout_seconds": 900,
             "params": {"spec": "${tasks.plan.outputs.result.spec}", "name": "${tasks.plan.outputs.result.name}", "formats": ["step", "stl", "pdf", "dxf"]}},
            {"id": "files", "type": "FILE_CHECK", "title": "Check the model and drawing files", "depends_on": ["build"],
             "params": {"files": [{"requirement": "R-STEP", "kind": "step", "path": "${tasks.build.outputs.result.step_file}"},
                                  {"requirement": "R-DWG-PDF", "kind": "pdf", "path": "${tasks.build.outputs.result.pdf_file}"},
                                  {"requirement": "R-DWG-DXF", "kind": "dxf", "path": "${tasks.build.outputs.result.dxf_file}"}]}},
            {"id": "verify", "type": "ASSERT", "title": "Test the measured assembly", "depends_on": ["build"],
             "params": {"source": "${tasks.build.outputs.result.summary}",
                        "checks": [{"requirement": "R-NO-INTERFERENCE", "path": "interference_count", "op": "eq", "value": 0},
                                   {"requirement": "R-FULLY-CHECKED", "path": "unchecked_pairs", "op": "eq", "value": 0},
                                   {"requirement": "R-CONNECTED", "path": "disconnected_groups", "op": "eq", "value": 0},
                                   {"requirement": "R-BOM", "path": "bom_lines", "op": "ge", "value": 1}]}},
            {"id": "package", "type": "ASSEMBLY_PACKAGE", "title": "Bundle the delivery package", "depends_on": ["plan", "build"],
             "params": {"name": "${tasks.plan.outputs.result.name}", "parts": "${tasks.plan.outputs.result.parts}", "params": "${tasks.plan.outputs.result.spec.parameters}",
                        "artifacts": ["${tasks.build.outputs.result.file_names.step}", "${tasks.build.outputs.result.file_names.stl}",
                                      "${tasks.build.outputs.result.file_names.pdf}", "${tasks.build.outputs.result.file_names.dxf}"],
                        "requested": ["${tasks.build.outputs.result.file_names.step}", "${tasks.build.outputs.result.file_names.pdf}", "${tasks.build.outputs.result.file_names.dxf}"]}},
            {"id": "package_check", "type": "ASSERT", "title": "Check the package is complete", "depends_on": ["package"],
             "params": {"source": "${tasks.package.outputs.package}",
                        "checks": [{"requirement": "R-PACKAGE", "path": "counts.fail", "op": "eq", "value": 0},
                                   {"requirement": "R-PACKAGE", "path": "missing", "op": "eq", "value": []}]}},
            {"id": "review", "type": "APPROVAL_GATE", "title": "Engineer review", "depends_on": ["files", "verify", "package_check"]},
        ],
    },
}


def list_templates(available_types: set[str]) -> list[dict[str, Any]]:
    out = []
    for key, d in TEMPLATES.items():
        needs = sorted({t["type"] for t in d["tasks"]})
        out.append({"key": key, "name": d["name"], "tasks": len(d["tasks"]), "needs": needs,
                    "available": all(n in available_types for n in needs)})
    return out


def get_template(key: str) -> dict[str, Any] | None:
    d = TEMPLATES.get(key)
    return deepcopy(d) if d else None
