# Coupled assemblies, joints, subassemblies, ports and one data form (backend)

One format, four mate types (coupling.py): face, coaxial, port, interface.
Every part but the base carries a mate. Code places the parts. The AI never writes a coordinate.

Joints (joints.py): "joint": {"type": "revolute"|"slider"|"fixed", "value", "limits", "pivot"}.
- Revolute turns about the mate's axis (shared axis, face normal, interface axis), optional pivot for a hinge edge.
- Slider moves along the mate's axis, or "axis" on a face mate.
- What is mated onto a jointed part moves with it. Mates place at value 0, the joint then poses the body.
- Posed parts keep "base_rotation", so a stored assembly couples again to the same place.
- Limits are checked. A slider explodes along its slide.

Subassemblies: "subassembly": "engine" or "engine/pistons".
- explode-mesh?group=engine takes only that group apart (a part name still works: it and what sits on it).
- explode-mesh?by=subassembly pulls each group away as one rigid block. With a group, its child groups are the blocks.
- The reply carries subassemblies {path: {parts, parent, children}}, joints, tree, base, sequence.

Ports (ports.py): every part has top, bottom, front, back, left, right, axis from its real bounding box.
- {"type": "port", "to": "jar", "to_port": "top"} stands for the face mate. GET /chats/{id}/parts/{id}/ports lists them.
- Not done: ports on individual holes and pins. That needs the CAD kernel.

One pipeline:
- Interface mates are solved and rule-checked in the coupled format (mating.py), so one list can mix interface and box mates.
  Placement matches the mated route's own solver exactly (tests/test_interface_coupling.py).
- An assembly built by the mated route now also stores "placed": the same parts with positions, the interface mate
  that placed each, and the pull direction. It explodes, takes joints and subassemblies like a coupled one.
  The rebuild, impact analysis and facts still read "assembly", so nothing existing changes.
- Parts that carry a mate but no layout are coupled, never rowed.

Earlier in this change set: honest summary wording for row and custom layouts, count + spacing for repeated parts,
mate-driven explode, floating-part check for coupled assemblies.

More than one mate per part ("also": [...]):
- The first mate places the part. Extra mates fill the directions the first leaves free (set "align": {"x": "none"} on
  the first) and must agree everywhere else, within 0.05 mm, or the error names the mate and the axis.
- Extra interface mates are closing mates: fit rules and frame alignment are checked, as the mated route does.
- A part waits until every part it is mated to is placed. The mated route's closing mates now come with "placed".

Any rotation: with the real solid available (assembly._template_aabb) mates and joint pivots use the true box of the
turned part, not the inflated box of its corners, so a part turned 30 degrees rests on its real edge. Without a
measuring function only quarter turns are accepted, as before.

Joints on interface-placed parts: tested on the real wheel corner (a spinning hub carries its rotor, nothing upstream
moves, the turn is the requested angle about the interface axis, sliders slide along the interface axis, a stored pose
couples again to the same place).

Tests: test_coupling (33), test_coupling_extras (18), test_joints (16), test_ports (6), test_interface_coupling (17), test_explode_mates (5),
4 added to test_conversation. 92 other modules that run without CadQuery are unchanged.
Not run here: a real CadQuery build (the kernel is not installed in the sandbox), so assembly._template_aabb is untested.
Not done: face or coaxial extra mates on a part placed by an interface mate (refused with a plain message), true B-rep
hole and pin ports, Android and web buttons.
