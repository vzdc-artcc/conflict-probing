from config import STAR_DESCENT_RATE_FPM, VERTICAL_TOLERANCE_FT
from core.flightplan_route import is_procedure_regex
from utils.faa import get_current_procedure, get_lat_lon, get_star_points
from utils.great_circle import get_distances


def get_star(route, arrival):
    """The STAR at the end of a route as (name, points from where the route joins it), or None.

    Runway transitions are left out, as they are only flown in the TRACON.
    """
    tokens = [token.split('/')[0] for token in (route or '').split() if token != 'DCT']
    while tokens and tokens[-1] == arrival:
        tokens.pop()
    if len(tokens) < 2 or not is_procedure_regex(tokens[-1]):
        return None

    star, entry = get_current_procedure(tokens[-1]), tokens[-2]
    transitions, common = get_star_points(arrival, star)
    names = [point['name'] for point in common]
    # a route can also join midway
    options = [transitions[entry]] if entry in transitions else [*transitions.values(), common]
    for points in options:
        start = next((i for i, point in enumerate(points) if point['name'] == entry), None)
        if start is None:
            continue
        points = points[start:]
        if points[-1]['name'] in names:
            points = points + common[names.index(points[-1]['name']) + 1:]
        return star, points
    return None


def add_star_fixes(route_lat_lon, points, arrival):
    """End the route with the points of the STAR, as decode_route leaves out its common part, and the arrival airport."""
    names = [waypoint['name'] for waypoint in route_lat_lon]
    airport = route_lat_lon[-1:] if names and names[-1] == arrival else []
    before = route_lat_lon[:len(names) - len(airport)]
    entry = points[0]['name']
    if entry in names:
        before = before[:len(names) - 1 - names[::-1].index(entry)]

    fixes = []
    # a STAR that ends in a hold has its last fix twice, and some end at the airport
    for name in dict.fromkeys(point['name'] for point in points):
        lat_lon = None if name == arrival else get_lat_lon(name)
        if lat_lon:
            fixes.append({'name': name, 'latitude': lat_lon[0], 'longitude': lat_lon[1]})
    return before + fixes + airport


def get_crossings(latitude, longitude, ground_speed, next_waypoints, points):
    """The altitude restrictions ahead, with their distance and time at the current speed."""
    restrictions = {point['name']: point for point in points
                    if point['min_altitude'] is not None or point['max_altitude'] is not None}
    crossings = []
    for waypoint, distance in zip(next_waypoints, get_distances(latitude, longitude, next_waypoints)):
        restriction = restrictions.get(waypoint['name'])
        if restriction and ground_speed:
            crossings.append({**waypoint, 'nm': round(distance, 1), 'mins': round(distance / ground_speed * 60, 2),
                              'min_altitude': restriction['min_altitude'],
                              'max_altitude': restriction['max_altitude']})
    return crossings


def get_latest_descent(altitude, crossings):
    """In how many minutes a level aircraft must start down to meet every crossing, or None if it can stay level."""
    return min((max(0, crossing['mins'] - (altitude - crossing['max_altitude']) / STAR_DESCENT_RATE_FPM)
                for crossing in crossings
                if crossing['max_altitude'] is not None and altitude > crossing['max_altitude'] + VERTICAL_TOLERANCE_FT),
               default=None)
