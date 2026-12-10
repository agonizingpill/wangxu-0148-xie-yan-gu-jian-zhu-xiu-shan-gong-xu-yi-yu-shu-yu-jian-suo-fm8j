"""复尺员抽查单：从仍可引用的勘录行均匀抽两行派工，派工结果不随晚到的撤回改变。"""
from random import SystemRandom

from runtime.errors import BusinessError
from runtime.records import expect, pick, read, require, rows

TABLE = 'spot_checks'
DRAW = SystemRandom()


def citable(conn):
    """Lines the register can still send to the field: recorded and not withdrawn."""
    return [row['code'] for row in rows(conn, 'SELECT code FROM source_lines WHERE withdrawn=0 ORDER BY code')]


def view(conn, code):
    """The immutable dispatch with each line's current check state."""
    ticket = require(conn, TABLE, code)
    lines = rows(conn, """SELECT d.slot, d.line, s.withdrawn
        FROM spot_check_lines d JOIN source_lines s ON s.code=d.line
        WHERE d.ticket=? ORDER BY d.slot""", (code,))
    for line in lines:
        line['status'] = 'exempt' if line.pop('withdrawn') else 'pending'
    return {'code': ticket['code'], 'created_at': ticket['created_at'], 'lines': lines}


def open_ticket(conn, body, role):
    expect(body, ('code',))
    code = read(body, 'code', 'code')
    if pick(conn, TABLE, code):
        return view(conn, code)
    pool = citable(conn)
    if not pool:
        raise BusinessError('No citable survey lines remain in the register', code='no_citable_lines')
    picks = pool if len(pool) == 1 else sorted(DRAW.sample(pool, 2))
    conn.execute('INSERT INTO spot_checks(code, actor_role) VALUES (?, ?)', (code, role))
    for slot, line in enumerate(picks, start=1):
        conn.execute('INSERT INTO spot_check_lines(ticket, slot, line) VALUES (?, ?, ?)', (code, slot, line))
    return view(conn, code)


def current(conn, body, role):
    """Return the original dispatch, including explicit exemption state."""
    return view(conn, read(body, 'code', 'code'))


def browse(conn, body, role):
    limit = read(body, 'limit', 'int:1:100', default=30)
    cursor = read(body, 'after', 'code', default=None)
    expect(body, ('limit', 'after'))
    where = []
    values = []
    if cursor is not None:
        where.append('code > ?')
        values.append(cursor)
    where_sql = ('WHERE ' + ' AND '.join(where)) if where else ''
    matches = rows(conn, f'SELECT * FROM spot_checks {where_sql} ORDER BY code LIMIT ?', (*values, limit + 1))
    return {'items': matches[:limit], 'next': matches[limit-1]['code'] if len(matches) > limit else None}
