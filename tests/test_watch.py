"""Test the deployed POSIX shell logic on a private, synthetic table only."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

WATCH = Path(__file__).resolve().parents[1] / "router/watch.sh"
CLIENT = "192.0.2.11"
HOST = "192.0.2.12"
EXEMPT = "-A PREROUTING -m set --match-set xkeen_deny_mac src -m comment --comment xkeen_rule -j RETURN"


def rule(proto, src=CLIENT):
    return (f"-A PREROUTING -s {src}/32 -p {proto} -m {proto}"
            f" --dport 53 -j DNAT --to-destination {HOST}:53")


MOCK = """
from pathlib import Path
import json, sys, os
f = Path(os.environ['TABLE'])
table = json.loads(f.read_text())
assert sys.argv[1:3] == ['-t', 'nat']
op, chain, *args = sys.argv[3:]
assert chain == 'PREROUTING'
if op == '-S':
    print(*table, sep=chr(10))
    sys.exit()
assert len(args) == 10 and args[1] == os.environ['DEVICE_IP'] and args[-1] == os.environ['SERVER_IP'] + ':53'
args[1] += '/32'
args[4:4] = ['-m',args[3]]
row = '-A PREROUTING ' + ' '.join(args)
if op == '-C':
    sys.exit(int(row not in table))
assert op in ('-I','-D')
if op == '-I':
    table.insert(0,row)
else:
    table.remove(row)
f.write_text(json.dumps(table))
with f.with_suffix('.ops').open('a') as out:
    out.write(op)
"""


class PriorityTest(unittest.TestCase):
    def test_restart_order_and_repeated_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            script = base/'iptables'
            script.write_text('#!' + sys.executable + '\n' + MOCK)
            script.chmod(0o700)
            path = base/'rules.json'
            env = dict(PATH=tmp+os.pathsep+os.environ['PATH'], TABLE=str(path),
                       DEVICE_IP=CLIENT, SERVER_IP=HOST, LOTOK_WATCH_ONCE='1')
            self.assertEqual(shutil.which("iptables", path=env["PATH"]), str(script))
            other = rule('udp', '192.0.2.19')
            for start in [[EXEMPT, other, rule('tcp'), rule('udp')],
                          [other, rule('udp'), EXEMPT], [other], [rule('tcp'), rule('udp'), EXEMPT, other]]:
                path.write_text(json.dumps(start))
                subprocess.run(['sh',str(WATCH)], env=env, check=True)
                fixed = json.loads(path.read_text())
                self.assertEqual([r for r in fixed if r not in [rule('udp'),rule('tcp')]],
                                 [r for r in start if r not in [rule('udp'),rule('tcp')]])
                for proto in ('udp','tcp'):
                    self.assertEqual(fixed.count(rule(proto)),1)
                    if EXEMPT in start:
                        self.assertLess(fixed.index(rule(proto)),fixed.index(EXEMPT))
                log = path.with_suffix('.ops')
                operations = log.read_text()
                subprocess.run(['sh',str(WATCH)], env=env, check=True)
                self.assertEqual(log.read_text(), operations)


if __name__ == '__main__':
    unittest.main()
