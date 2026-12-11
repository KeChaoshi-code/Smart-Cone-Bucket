"""Pure bookkeeping rules; never emit motor/steering/stop commands."""
ACTIVE = {'created','grouping','ready','active','returning','paused'}
TERMINAL = {'completed','failed','aborted'}
EXCEPTIONS = {'offline','tilted','displaced','follow_lost','failed'}


def next_operation(current, action, paused_from=None):
    transitions = {'start-grouping': ('created','grouping'), 'mark-ready': ('grouping','ready'),
                   'start': ('ready','active'), 'start-return': ('active','returning'), 'complete': ('returning','completed')}
    if action == 'abort' and current in ACTIVE: return 'aborted'
    if action == 'fail' and current in ACTIVE - {'created'}: return 'failed'
    if action == 'pause' and current in {'grouping','ready','active','returning'}: return 'paused'
    if action == 'resume' and current == 'paused' and paused_from in {'grouping','ready','active','returning'}: return paused_from
    if action == 'start-return' and current == 'paused': return 'returning'
    if action in transitions and transitions[action][0] == current: return transitions[action][1]
    raise ValueError('Illegal cone operation transition')


def next_member(current, target, operation, recovery=None):
    if operation in TERMINAL: raise ValueError('Operation has ended')
    if target in EXCEPTIONS: return target
    previous = recovery if current in EXCEPTIONS else current
    allowed = {'assigned': {'created','grouping','ready'}, 'following': {'active','returning'},
               'parked': {'active','paused'}, 'rejoining': {'returning'},
               'returning': {'returning'}, 'returned': {'returning'}}
    if operation not in allowed.get(target, set()): raise ValueError('Member phase mismatch')
    if current in EXCEPTIONS and target == previous: return target
    if current == target: return target
    if (previous,target) in {('assigned','following'),('following','returning'),('rejoining','following'),
                            ('rejoining','returning'),('returning','returned')}:
        return target
    raise ValueError('Parking/rejoining require their explicit local-result confirmation')


def observed_geometry(points, *, enclosure=False, track_closed=False):
    """Only measured parked points; a label alone cannot force a polygon."""
    if len(points) < 2 or len(set(points)) < 2: return None
    values = list(points)
    if enclosure and track_closed and len(set(values)) >= 3:
        values.append(values[0])
        return 'POLYGON((' + ','.join(f'{x} {y}' for x,y in values) + '))'
    return 'LINESTRING(' + ','.join(f'{x} {y}' for x,y in values) + ')'
