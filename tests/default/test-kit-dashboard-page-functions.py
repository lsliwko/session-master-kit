#!/usr/bin/env python3
"""Functions of the dashboard page, run with node on a page without a server (skipped without node): the counts of the ledger check, the
controls of the safety net, the state of a question which is for information, and the mark for new context limits."""
import json, pathlib, shutil, subprocess, sys, unittest

HERE = pathlib.Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1]))
import kit as tkit  # noqa: E402
sys.path.pop(0)

APP = HERE.parents[2] / "session-master-kit/assets/v2/app.js"
HARNESS = tkit.load_path("taskloop_panel", HERE.with_name("test-kit-taskloop-panel.py")).HARNESS


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Functions(unittest.TestCase):
	def node(self, script):
		"""The JSON a script prints which runs after the page's code."""
		out = subprocess.run(["node", "-", str(APP)], input=HARNESS + "(async () => {\n" + script + "\n})();", capture_output=True, text=True, timeout=150)
		self.assertEqual(out.returncode, 0, out.stderr)
		return json.loads(out.stdout)

	def test_differences_are_counted_per_reason(self):
		"""Each reason once, in the order of its first appearance, with its number."""
		got = self.node("print(get('driftCounts')(['a', 'b', 'a', 'a'].map(reason => ({reason}))));")
		self.assertEqual(got, [{"reason": "a", "count": 3}, {"reason": "b", "count": 1}])

	def test_the_safety_net_saves_and_takes_back(self):
		"""Each control sends its own value and shows the saved one; a refused save leaves panel and control as they were."""
		got = self.node("""
const p = page(), shown = () => p.panels.context.data.context.self_compaction.safety_net;
p.panels.context = {data: {context: {self_compaction: {safety_net: {enabled: true, minutes: 50, tokens: 150000}}}}};
answer = async (method, path, body) => body;
calls.length = 0;
await p.setSafetyNet('enabled', {checked: false}); await p.setSafetyNet('minutes', {value: '34'}); await p.setSafetyNet('tokens', {value: '200000'});
const sent = calls.filter(c => c[0] === 'PATCH').map(c => c[2]), saved = {...shown()};
answer = async () => { throw new Error('refused'); };
const box = {checked: true}, field = {value: '99'};
await p.setSafetyNet('enabled', box); await p.setSafetyNet('minutes', field);
print({sent, saved, box, field, after: shown()});""")
		self.assertEqual(got["sent"], [{"safety_net_compaction": False}, {"safety_net_compaction_minutes": 34}, {"safety_net_compaction_tokens": 200000}])
		self.assertEqual(got["saved"], {"enabled": False, "minutes": 34, "tokens": 200000})
		self.assertEqual((got["box"], got["field"], got["after"]), ({"checked": False}, {"value": 34}, got["saved"]))

	def test_a_question_for_information_waits_for_nobody(self):
		"""It is named so while it is answered; without the mark, or asked again, it is an ordinary question."""
		got = self.node("""
const p = page(), q = (turn, info) => p.questionAction({turn, info, read: false});
print([q('answered', true), q('answered', false), q('master', true)].map(text => text === 'For information'));""")
		self.assertEqual(got, [True, False, False])

	def test_new_context_limits_are_counted(self):
		"""New cache lifetimes count; a provider without news shows no mark."""
		got = self.node("const p = page(); print([{new_lifetimes: [{}, {}]}, {}].map(pc => p.newCount(pc)));")
		self.assertEqual(got, [2, 0])


if __name__ == "__main__":
	unittest.main()
