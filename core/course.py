"""Works out whether an aircraft flies its route, a direct to a later fix, or a heading."""
from config import (DIRECT_TO_DEGREES, HEADING_DEGREES, HEADING_PREDICTION_MINUTES, MAX_ROUTE_DEVIATION_NM,
                    STEADY_TRACK_DEGREES, TURNING_PREDICTION_MINUTES, WAYPOINT_TOLERANCE_NM)
from core.position_prediction import track_between_points
from utils.great_circle import great_circle_destination, haversine_distance, nearest_point_on_path

# so that an aircraft that doesn't move, e.g. a paused simulator, is still predicted
MIN_HEADING_NM = 0.1


def angle_between_tracks(a, b):
    return abs((a - b + 180) % 360 - 180)


def get_next_waypoints(ac, segment):
    """The waypoints ahead, and the course: ROUTE, DIRECT, HEADING, or while the track isn't steady or known yet,
    ROUTE_TURNING on the route and TURNING off it.
    """
    route = ac['route_lat_lon']
    position = (ac['latitude'], ac['longitude'])
    remaining = route[route.index(segment[1]):] if segment else []
    track, previous_track = ac['track'], ac['previous_track']

    if track is None or previous_track is None or angle_between_tracks(track, previous_track) > STEADY_TRACK_DEGREES:
        if remaining:
            return remaining, 'ROUTE_TURNING'
        return [_get_heading_waypoint(ac, ac['heading'] if track is None else track, TURNING_PREDICTION_MINUTES)], 'TURNING'

    def is_toward(waypoint, degrees):
        bearing = track_between_points(*position, waypoint['latitude'], waypoint['longitude'])
        return angle_between_tracks(track, bearing) <= degrees

    def distance(waypoint):
        return haversine_distance(*position, waypoint['latitude'], waypoint['longitude'])

    if remaining and (distance(remaining[0]) < WAYPOINT_TOLERANCE_NM or is_toward(remaining[0], HEADING_DEGREES)):
        return remaining, 'ROUTE'

    if segment:
        later = remaining[1:]
    else:
        # not the fixes that it passed
        def to_arrival(latitude, longitude):
            return haversine_distance(latitude, longitude, route[-1]['latitude'], route[-1]['longitude'])
        later = [waypoint for waypoint in route
                 if to_arrival(waypoint['latitude'], waypoint['longitude']) < to_arrival(*position)]
    for i, waypoint in enumerate(later):
        if distance(waypoint) > WAYPOINT_TOLERANCE_NM and is_toward(waypoint, DIRECT_TO_DEGREES):
            return later[i:], 'DIRECT'

    return [_get_heading_waypoint(ac, track, HEADING_PREDICTION_MINUTES)], 'HEADING'


def get_route_deviation(ac, after_gap):
    """The nearest point of the route and the fix after it. None if far away, or if that part wasn't decoded."""
    position = (ac['latitude'], ac['longitude'])
    nearest = None
    for start, end in zip(ac['route_lat_lon'], ac['route_lat_lon'][1:]):
        point = nearest_point_on_path((start['latitude'], start['longitude']), (end['latitude'], end['longitude']), position)
        nm = haversine_distance(*position, *point)
        if nm <= MAX_ROUTE_DEVIATION_NM and (nearest is None or nm < nearest['nm']):
            nearest = {'nm': round(nm, 1), 'latitude': point[0], 'longitude': point[1], 'next_waypoint': end}
    return None if nearest and nearest['next_waypoint']['name'] in after_gap else nearest


def _get_heading_waypoint(ac, track, minutes):
    # slightly further, as the prediction ends before its last waypoint
    nm = max(ac['ground_speed'] * (minutes + 0.01) / 60, MIN_HEADING_NM)
    latitude, longitude = great_circle_destination(ac['latitude'], ac['longitude'], track, nm)
    return {'name': f'HDG {round(track) or 360:03}', 'latitude': latitude, 'longitude': longitude}
