"""Helpers for the validity in time of the rows (time_stamp, time_exp).

The same helpers as in qchitool: data are never deleted, a row is expired by
setting its ``time_exp``. The node never writes the database: these
helpers are reached only through the ``now()``, ``expire()`` and
``expired()`` methods that the node's models inherited from the qchitool
models, and the queries of the node use ``models.TimeWindow`` instead.

Note: :func:`datatimenow` returns the local time of the server process,
naive (not timezone-aware).
"""
import datetime
from copy import deepcopy


def datatimenow(returnobject = False):
    """The current time (naive, local time of the process).

    Args:
        returnobject: True for a datetime, False for a
            ``"YYYY-MM-DD HH:MM:SS"`` string.
    """
    if returnobject:
        return datetime.datetime.now()
    else:
        return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

def dataexpire(obj):
    """Expire a row, keeping an active copy of it.

    Saves a copy of ``obj`` as a new row with a fresh ``time_stamp``, then
    sets ``time_exp`` of ``obj`` to now and saves it.

    Returns:
        the new copy, to be modified and saved by the caller.
    """
    old_obj = deepcopy(obj)
    old_obj.id = None
    old_obj.now()
    old_obj.save()
    obj.time_exp = datatimenow()
    obj.save()
    return old_obj

def checkexpired(obj, timecheck = None):
    """Whether ``obj`` had expired at ``timecheck`` (default: now).

    Returns:
        bool: True if ``obj.time_exp`` is set and earlier than
        ``timecheck``.
    """
    result = False
    if obj.time_exp:
        if timecheck:
            if obj.time_exp < timecheck:
                result =  True
        else:
            if obj.time_exp < datatimenow(returnobject = True):
                result = True
    return result