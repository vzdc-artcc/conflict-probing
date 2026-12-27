import re

from utils.faa import deconstruct_awy, get_lat_lon, deconstruct_procedure


def route_to_lat_lon(route_str):
    return decode_route(route_str)[0]


def decode_route(route_str):
    """The waypoints of a route, and the names of those after a part that wasn't decoded."""
    waypoints = route_str.split(' ')
    waypoints = [wp.split('/')[0] for wp in waypoints if wp != 'DCT' and wp != '']
    # Amended routes often end with the arrival, which callers add too. A repeat would keep the STAR from expanding.
    waypoints = [wp for i, wp in enumerate(waypoints) if i == 0 or wp != waypoints[i - 1]]

    names = []  # None is a part that wasn't decoded
    for i, waypoint in enumerate(waypoints):
        previous_wp = waypoints[i - 1] if i > 0 else None
        next_wp = waypoints[i + 1] if i + 1 < len(waypoints) else None

        if is_procedure_regex(waypoint):
            # a SID is the 2nd token, a STAR the 2nd to last
            transition = next_wp if i == 1 else None
            if i == len(waypoints) - 2:
                transition = waypoints[i - 1]
            points = deconstruct_procedure(waypoint, transition)
            # the part at the airport isn't decoded
            names.extend([None, *points] if i == 1 else [*points, None])
        elif is_airway_regex(waypoint):
            points = deconstruct_awy(waypoint, previous_wp, next_wp)
            # neighboring fixes have no points between them
            is_known = points or (deconstruct_awy(waypoint, previous_wp, None) and deconstruct_awy(waypoint, None, next_wp))
            names.extend(points if is_known else [None])
        else:
            names.append(waypoint)

    coordinates = []
    after_gap = set()
    is_gap = False
    for name in names:
        if name is None:
            is_gap = True
            continue
        # a fix can end one part of the route and start the next
        if coordinates and coordinates[-1]['name'] == name:
            continue
        lat_lon = get_lat_lon(name)
        if lat_lon is None:
            is_gap = True
        else:
            lat, lon = lat_lon
            if is_gap:
                after_gap.add(name)
            is_gap = False
            coordinates.append({
                'name': name,
                'latitude': lat,
                'longitude': lon
            })

    return coordinates, after_gap


def is_airway_regex(str):
    # AR and BR are over the Atlantic and the Bahamas
    return bool(re.match(r"^(?:AR|BR|[ABGHJLMQRTVY])\d{1,3}$", str))

def is_procedure_regex(str):
    return bool(re.match(r"^[A-Z]{3,5}\d$", str))
