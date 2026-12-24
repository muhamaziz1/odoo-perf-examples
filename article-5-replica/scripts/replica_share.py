"""How much of my load would a read replica take away? Read it from the Odoo 18 log, before buying one.

Point db_replica_host at the database server you already have, restart, let people work, then:
    python replica_share.py odoo.log

With db_replica_host set, Odoo ends every HTTP log line with the cursor it used:
ro (would go to the replica), rw (stays on the primary), ro->rw (tried read-only, ran twice).
"""
import collections
import re
import sys

LINE = re.compile(r'"(?:GET|POST) (\S+) HTTP/[\d.]+" \d+ \S+ (\d+) ([\d.]+) ([\d.]+) (ro->rw|ro|rw|-)\s*$')
COLOR = re.compile(r'\x1b\[[\d;]*m')


def main(path):
    count, seconds = collections.Counter(), collections.Counter()
    stays = collections.Counter()
    with open(path, encoding='utf-8', errors='replace') as log:
        for line in log:
            found = LINE.search(COLOR.sub('', line))
            if not found:
                continue
            url, _queries, sql_time, _rest, mode = found.groups()
            count[mode] += 1
            seconds[mode] += float(sql_time)
            if mode != 'ro':
                stays[re.sub(r'\?.*|/\d+', '', url)] += float(sql_time)
    total = sum(seconds.values())
    if not total or not (count['ro'] or count['rw']):
        sys.exit('No ro/rw marks in this log. Is db_replica_host set?')
    print('%-8s %9s %14s %7s' % ('cursor', 'requests', 'SQL seconds', 'share'))
    for mode in ('ro', 'rw', 'ro->rw', '-'):
        if count[mode]:
            print('%-8s %9d %14.1f %6.0f%%' % (mode, count[mode], seconds[mode], 100 * seconds[mode] / total))
    print('\nStays on the primary, heaviest first:')
    for url, value in stays.most_common(10):
        print('%8.1f s  %s' % (value, url))


if __name__ == '__main__':
    main(sys.argv[1])
