"""Whole-library nearest-time matching; no device or folder role filters."""
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime

from .store import ELIGIBLE, coordinates
from ..matching import wall_clock_seconds


def nearest_pairs(rows, same_day=True):
    anchors = defaultdict(list)
    targets = []
    for row in rows:
        try:
            stamp = wall_clock_seconds(row['capture_time_normalized'])
            day = datetime.fromisoformat(row['capture_time_normalized'].replace('Z','+00:00')).date().isoformat() if same_day else '*'
        except (TypeError, ValueError, OverflowError):
            continue
        if row['has_gps']:
            try:
                lat,lon = coordinates(row['latitude'],row['longitude'])
            except (TypeError,ValueError):
                continue
            anchors[day].append((stamp,row['id'],lat,lon))
        elif row['writable'] and not row['pending']:
            targets.append((row,day,stamp))
    grouped = {}
    conflicts = set()
    for day, points in anchors.items():
        by_time = defaultdict(list)
        for point in sorted(points):
            by_time[point[0]].append(point)
        for stamp, candidates in by_time.items():
            if len({(p[2],p[3]) for p in candidates}) > 1:
                conflicts.add((day,stamp))
        values = [items[0] for items in by_time.values()]
        grouped[day] = ([v[0] for v in values], values)
    pairs = []
    for row,day,stamp in targets:
        times, values = grouped.get(day, ([],[]))
        pos = bisect_left(times,stamp)
        candidates = values[max(0,pos-1):pos+1]
        if not candidates:
            continue
        closest = min(candidates,key=lambda point:(abs(point[0]-stamp),point[0],point[1]))
        if (day,closest[0]) in conflicts:
            continue
        pairs.append({'id':row['id'],'anchor':closest[1],'delta':abs(closest[0]-stamp),
                      'latitude':closest[2],'longitude':closest[3],'path':row['relative_path']})
    return len(targets), sorted(pairs,key=lambda p:p['delta']), sum(len(v) for v in anchors.values())


def load_candidates(store):
    with store.connect() as db:
        return [dict(row) for row in db.execute(f'''SELECT m.id,m.capture_time_normalized,m.has_gps,
           m.latitude,m.longitude,m.relative_path, CASE WHEN {ELIGIBLE} THEN 1 ELSE 0 END writable,
           CASE WHEN d.state IN ('pending','failed','skipped') THEN 1 ELSE 0 END pending
           FROM wb_classified m LEFT JOIN wb_desired d ON d.media_id=m.id
           WHERE m.status='indexed' AND m.photo_kind='camera' AND m.screenshot_state='no' AND m.media_kind IN ('image','video')
             AND m.capture_time_normalized IS NOT NULL''')]
