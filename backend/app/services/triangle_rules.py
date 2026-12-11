"""Task state changes are explicit; no device status or event transition implied."""
TERMINAL = {'completed','rejected','aborted','failed'}
ACTIVE = {'created','checking','deploying','deployed','return_requested','returning','paused'}
WEB_ACTIONS = {
    'start': {'created': 'checking'},
    'request-return': {'deployed': 'return_requested', 'paused': 'return_requested'},
    'abort': {'created': 'aborted', 'checking': 'aborted'},
}
DEVICE_EDGES = {
    'deploying': {'checking'}, 'deployed': {'deploying'},
    'returning': {'return_requested'}, 'completed': {'returning'},
    'rejected': {'checking'},
    'paused': {'deploying','deployed','returning'},
    'aborted': {'checking','deploying','deployed','return_requested','returning','paused'},
    'failed': ACTIVE - {'created'},
}
def next_task_status(current, action, *, device=False):
    if device:
        if current in DEVICE_EDGES.get(action, set()): return action
    else:
        target = WEB_ACTIONS.get(action, {}).get(current)
        if target: return target
    raise ValueError('Illegal triangle task transition')
