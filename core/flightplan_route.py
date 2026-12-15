import re

from utils.faa import deconstruct_awy, get_lat_lon, deconstruct_procedure


def route_to_lat_lon(route_str):
    waypoints = route_str.split(' ')
    waypoints = [wp.split('/')[0] for wp in waypoints if wp != 'DCT' and wp != '']

    names = []
    for i, waypoint in enumerate(waypoints):
        previous_wp = waypoints[i - 1] if i > 0 else None
        next_wp = waypoints[i + 1] if i + 1 < len(waypoints) else None

        if is_procedure_regex(waypoint):
            # a SID is the 2nd token, a STAR the 2nd to last
            transition = next_wp if i == 1 else None
            if i == len(waypoints) - 2:
                transition = waypoints[i - 1]
            names.extend(deconstruct_procedure(waypoint, transition))
        elif is_airway_regex(waypoint):
            names.extend(deconstruct_awy(waypoint, previous_wp, next_wp))
        else:
            names.append(waypoint)

    coordinates = []
    for name in names:
        # a fix can end one part of the route and start the next
        if coordinates and coordinates[-1]['name'] == name:
            continue
        lat_lon = get_lat_lon(name)
        if lat_lon:
            lat, lon = lat_lon
            coordinates.append({
                'name': name,
                'latitude': lat,
                'longitude': lon
            })

    return coordinates


def is_airway_regex(str):
    return bool(re.match(r"^[JVQT]\d{1,3}$", str))

def is_procedure_regex(str):
    return bool(re.match(r"^[A-Z]{3,5}\d$", str))
