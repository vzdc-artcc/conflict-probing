from config import CONFIRM_UPDATES, CONFIRM_WINDOW_UPDATES, FIRM_CONFLICT_MINUTES, HOLD_UPDATES

# after a longer gap, start again
MAX_GAP_SECONDS = 120


class ConflictHistory:
    """Hides brief conflicts and gaps. A refresh with the same VATSIM data doesn't count as an update."""

    def __init__(self):
        self.update = 0
        self.first_update = None
        self.updated_at = None
        self.positions = None
        self.pairs = {}

    def get_updates_seen(self):
        return {pair: len(entry['seen']) for pair, entry in self.pairs.items()}

    def stabilize(self, conflicts, aircraft, now):
        """The conflicts to show. conflicts is from find_conflicts, and aircraft has all that are tracked, by callsign."""
        positions = {callsign: (ac['latitude'], ac['longitude']) for callsign, ac in aircraft.items()}
        is_first = self.updated_at is None or now - self.updated_at > MAX_GAP_SECONDS
        if is_first:
            self.pairs = {}
        if positions != self.positions:
            self.update += 1
        if is_first:
            self.first_update = self.update
        self.positions, self.updated_at = positions, now

        for key, info in conflicts.items():
            entry = self.pairs.setdefault(tuple(sorted(key)), {'seen': set(), 'shown': False, 'conflicts': {}})
            entry['seen'].add(self.update)
            entry['seen_at'] = now
            entry['conflicts'][key] = info

        shown = {}
        for pair, entry in list(self.pairs.items()):
            missing = self.update - max(entry['seen'])
            if missing > HOLD_UPDATES or any(callsign not in aircraft for callsign in pair):
                del self.pairs[pair]
                continue
            oldest = self.update - max(CONFIRM_WINDOW_UPDATES, HOLD_UPDATES + 1)
            entry['seen'] = {update for update in entry['seen'] if update > oldest}
            if missing == 0 and not entry['shown']:
                recent = [update for update in entry['seen'] if update > self.update - CONFIRM_WINDOW_UPDATES]
                entry['shown'] = len(recent) >= CONFIRM_UPDATES or _is_urgent(entry)

            # the first ones can't be confirmed, and hiding them would look like there are none
            if entry['shown'] or self.update == self.first_update:
                elapsed = (now - entry['seen_at']) / 60 if missing else 0
                for key, info in entry['conflicts'].items():
                    minutes = max(0, round(info['conflict']['conflict_time_minutes_ahead'] - elapsed, 3))
                    shown[key] = {**info, 'ac': aircraft[key[0]],
                                  'conflict': {**info['conflict'], 'conflict_time_minutes_ahead': minutes}}
        return shown


def _is_urgent(entry):
    return any(info['conflict']['conflict_level'] == 'RED'
               and info['conflict']['conflict_time_minutes_ahead'] < FIRM_CONFLICT_MINUTES
               for info in entry['conflicts'].values())
