"""Catalogue of every Horus QC check: severity and plain-language guidance."""

from dataclasses import dataclass

CRITICAL = "critical"
HIGH = "high"
MEDIUM = "medium"
LOW = "low"

SEVERITY_RANK = {CRITICAL: 0, HIGH: 1, MEDIUM: 2, LOW: 3}
SEVERITY_COLORS = {
    CRITICAL: "#d7191c",
    HIGH: "#f07c1a",
    MEDIUM: "#f2c12e",
    LOW: "#2b9fb3",
}

BUILDING = "building"
ROAD = "road"


@dataclass(frozen=True)
class CheckDef:
    key: str
    target: str
    title: str
    severity: str
    why: str
    steps: tuple
    default_on: bool = True
    live: bool = True  # also re-checked while you edit (needs only the features around the edit)


_CHECKS = [
    # ------------------------------------------------------------------ buildings
    CheckDef(
        "b_null", BUILDING, "Empty building", CRITICAL,
        "The feature has no geometry, so it can't be shown, measured or checked.",
        ("Open the attribute table and find the feature.",
         "Delete it, or draw its footprint again."),
    ),
    CheckDef(
        "b_invalid", BUILDING, "Invalid geometry", HIGH,
        "The outline is broken (for example a hole outside the building or too few corners), "
        "so areas and overlaps involving it are unreliable.",
        ("Zoom to the marker: it sits on the exact problem spot.",
         "Use the Vertex tool to move or delete the vertex causing it, or redraw the building."),
    ),
    CheckDef(
        "b_self_intersection", BUILDING, "Outline crosses itself", HIGH,
        "The outline crosses itself like a bow-tie, usually because two corners were clicked in the wrong order.",
        ("Zoom to the marker at the crossing point.",
         "With the Vertex tool, drag one of the crossing vertices back to its correct corner."),
    ),
    CheckDef(
        "b_multipart", BUILDING, "Several buildings in one feature", MEDIUM,
        "One feature holds several separate polygons. Each building should be its own feature.",
        ("Check that every part is a real building.",
         "Use Vector › Geometry Tools › Multipart to Singleparts, or redraw the extra parts as new features."),
    ),
    CheckDef(
        "b_duplicate", BUILDING, "Duplicate building", CRITICAL,
        "Two features cover almost the same footprint, usually a building drawn or pasted twice.",
        ("Compare the two outlines (the other one is dashed).",
         "Keep the better one and delete the other."),
    ),
    CheckDef(
        "b_contained", BUILDING, "Building inside another", HIGH,
        "A smaller building lies completely inside a bigger one, which is almost always a mistake.",
        ("Check the imagery: is it one building or two?",
         "One building: delete the inner feature.",
         "Two buildings: redraw them so they share a wall instead of overlapping."),
    ),
    CheckDef(
        "b_overlap", BUILDING, "Overlapping buildings", HIGH,
        "Two buildings overlap by a large share of the smaller one. Usually one was not shifted to its base "
        "or was shifted onto its neighbour.",
        ("Look at the imagery and decide which outline is wrong.",
         "Move that building to its base with the Move Feature tool, or fix its vertices."),
    ),
    CheckDef(
        "b_shared_wall", BUILDING, "Thin overlap on a shared wall", LOW,
        "Attached houses overlap by a thin sliver along their common wall, a small digitising slip.",
        ("Turn snapping on and move the wall vertices of one building onto the other's wall.",),
    ),
    CheckDef(
        "b_gap", BUILDING, "Tiny gap between buildings", LOW,
        "Two buildings almost touch but leave a hairline gap. Attached houses should usually share the wall.",
        ("Check the imagery: are the buildings attached?",
         "If so, turn snapping on and move the wall vertices onto the neighbour's wall.",
         "If there's a real alley, press Ignore."),
    ),
    CheckDef(
        "b_on_road", BUILDING, "Building on road", HIGH,
        "The building overlaps the road. Usually it wasn't shifted to its base, or the road is misaligned.",
        ("Compare with the imagery: is the building or the road in the wrong place?",
         "Move the building to its base with the Move Feature tool, or move the road vertices.",
         "If the building really encroaches on the road, press Ignore and report it."),
    ),
    CheckDef(
        "b_no_access", BUILDING, "No road reaches this building", LOW,
        "The building sits inside a block of houses and no road comes near it. In a village every house is "
        "reached by some street or alley, so one is probably missing between the houses.",
        ("Look along the narrow gaps next to it in the imagery: switch imagery, or use Shadow boost to see the "
         "shadow lines of alleys.",
         "If there is an alley or path, draw it as a road joined to the network.",
         "If the house is reached through another one or a courtyard, press Ignore."),
    ),
    CheckDef(
        "b_ref_missing", BUILDING, "Reference sees a building you haven't drawn", LOW,
        "Google or Microsoft footprints (AI on imagery of 2023-2024) show a building here, and your layer has "
        "none. Houses under trees or in fields are easy to miss. Shown only with Reference buildings loaded.",
        ("Look closely at the imagery here; try older imagery in Google Earth, before the trees grew.",
         "If there is a building, draw it from the imagery (don't copy the reference outline).",
         "If it was demolished, or the reference is wrong, press Ignore."),
        live=False,  # needs the reference buildings, loaded with Check
    ),
    CheckDef(
        "b_ref_split", BUILDING, "Reference sees several buildings in yours", LOW,
        "Google or Microsoft footprints show two or more buildings where you drew one: maybe attached houses "
        "drawn as one. Shown only with Reference buildings loaded.",
        ("Look for a shadow line, a parapet or a change of roof colour across the roof.",
         "If they are separate houses, split it with the Split Features tool.",
         "If it really is one building, press Ignore."),
        live=False,
    ),
    CheckDef(
        "b_crosses_grid", BUILDING, "Building crosses grid edge", MEDIUM,
        "The building is cut by a grid boundary. It belongs to the grid that holds its centre.",
        ("If its centre is in your grid, correct it as usual.",
         "Tell whoever works on the neighbouring grid, so it isn't edited twice."),
    ),
    CheckDef(
        "b_outside_grid", BUILDING, "Building outside all grids", HIGH,
        "The building lies outside every grid cell, so nobody is assigned to review it.",
        ("Check that the grid layer is complete.",
         "If the building is real, report it so the grid can be extended."),
    ),
    # ------------------------------------------------------------------ roads
    CheckDef(
        "r_null", ROAD, "Empty road", CRITICAL,
        "The road feature has no geometry.",
        ("Delete it, or draw the road again.",),
    ),
    CheckDef(
        "r_invalid", ROAD, "Invalid road line", HIGH,
        "The road line is broken (for example it has too few points).",
        ("Redraw the road.",),
    ),
    CheckDef(
        "r_self_intersection", ROAD, "Road crosses itself", MEDIUM,
        "The road line loops over itself, often from a zig-zag while digitising.",
        ("Zoom to the marker at the crossing.",
         "Delete or move the vertices that make the loop."),
    ),
    CheckDef(
        "r_multipart", ROAD, "Several roads in one feature", MEDIUM,
        "One road feature holds several disconnected lines.",
        ("Use Vector › Geometry Tools › Multipart to Singleparts, or redraw the parts.",),
    ),
    CheckDef(
        "r_duplicate", ROAD, "Duplicate road", HIGH,
        "Two road features run along the same line for almost their whole length.",
        ("Keep the better-aligned one and delete the other.",),
    ),
    CheckDef(
        "r_overlap", ROAD, "Roads on top of each other", MEDIUM,
        "Two roads share part of their line. Roads should meet at a junction, not run on top of each other.",
        ("Remove the doubled part from one of the roads.",),
    ),
    CheckDef(
        "r_undershoot", ROAD, "Road stops short of junction", MEDIUM,
        "The road ends a few metres before another road, so the network isn't connected.",
        ("Turn snapping on and drag the road end onto the other road.",
         "If it's a real dead end, press Ignore."),
    ),
    CheckDef(
        "r_overshoot", ROAD, "Road runs past junction", LOW,
        "The road crosses another road and continues a few metres past it, leaving a short tail.",
        ("Delete the tail vertices so the road ends on the junction.",
         "If the road really continues, extend it properly."),
    ),
    CheckDef(
        "r_dead_end", ROAD, "Dead end", LOW,
        "The road end isn't connected to anything. Rural tracks often really are dead ends.",
        ("Check the imagery: does the road continue?",
         "Extend it if needed, otherwise press Ignore."),
    ),
    CheckDef(
        "r_isolated", ROAD, "Road not connected to network", MEDIUM,
        "A small group of roads isn't connected to the main road network.",
        ("Check whether it should join a nearby road, and connect it with snapping on.",),
        live=False,  # needs the whole road network
    ),
]

CHECKS = {c.key: c for c in _CHECKS}
BUILDING_CHECKS = [c for c in _CHECKS if c.target == BUILDING]
ROAD_CHECKS = [c for c in _CHECKS if c.target == ROAD]
LIVE_CHECKS = {c.key for c in _CHECKS if c.live}
DEFAULT_ENABLED = {c.key for c in _CHECKS if c.default_on}
