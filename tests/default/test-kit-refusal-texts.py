"""Every refusal text of the kit's hooks names what to do instead."""
import ast
import glob
import os
import re
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)

KIT = tkit.kit_dir()
# the hooks and the checks that they call
FILES = ("*hook*.py", "smk/cli/master_entry.py", "smk/jobqueue/machine_runs.py", "smk/hooks/*.py", "smk/session/*.py")
# reasons that are the whole refusal behind a bare "BLOCKED:" of their caller: file -> functions and constants
REASONS = {"smk/session/work_zone.py": ("_agent_reason", "_master_reason", "refusal"),
           "smk/session/write_places.py": ("refused", "_databases_text"),
           "smk/session/docs_first.py": ("_message",),
           "smk/hooks/end_by_name.py": ("REASON",)}
# a command to run, or an instruction: a verb that starts a sentence, a clause or an alternative
VERBS = ("add", "ask", "change", "choose", "close", "copy", "coordinate", "delete", "do", "edit", "enable", "end", "free", "give", "keep",
         "move", "name", "put", "read", "remove", "report", "retry", "run", "send", "set", "start", "try", "use", "wait", "write")
REMEDY = re.compile(r"master\.py [\w\"-]|python3 -I |\bgo(?:es)? only through\b|"
                    r"(?:^|[.:;,(]\s*|\b(?:or|and|then)\s+)(?:%s)\b|\bmust (?:name|start|use)\b" % "|".join(VERBS), re.I)
PREFIX = re.compile(r"^(?:BLOCKED|Blocked)(?: \([^()]*\))?(?::| (?=[a-z]))\s*")
HOLE = "{}"


def text(node):
	"""The string that NODE builds, with HOLE for what only the run knows; None when NODE builds no string."""
	if isinstance(node, ast.Constant):
		return node.value if isinstance(node.value, str) else None
	if isinstance(node, ast.JoinedStr):
		return "".join(v.value if isinstance(v, ast.Constant) else HOLE for v in node.values)
	if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
		left = text(node.left)
		if left is None:
			return None
		if isinstance(node.op, ast.Mod):
			return re.sub(r"%[-#0-9.]*[sdrif]", HOLE, left)
		right = text(node.right)
		return left + (HOLE if right is None else right)
	if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "format":
		return text(node.func.value)
	return None


def strings(tree):
	"""(line, text) of every outermost string expression of TREE, docstrings left out."""
	docs = {id(n.body[0].value) for n in ast.walk(tree)
	        if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef)) and n.body and isinstance(n.body[0], ast.Expr)}
	todo = [tree]
	while todo:
		node = todo.pop()
		found = None if id(node) in docs else text(node)
		if found is None:
			todo.extend(ast.iter_child_nodes(node))
		else:
			yield node.lineno, found


def named(tree, names):
	"""The nodes of the functions and constants NAMES of TREE."""
	for node in ast.walk(tree):
		if isinstance(node, ast.FunctionDef) and node.name in names:
			yield node
		elif isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in names for t in node.targets):
			yield node


def without_remedy(source, names=()):
	"""(line, text) of the refusals of SOURCE that do not name what to do; NAMES: its functions and constants that return a reason."""
	tree = ast.parse(source)
	found = set()
	for line, value in strings(tree):
		if PREFIX.match(value) and PREFIX.sub("", value).replace(HOLE, "").strip(" .()-:") and not REMEDY.search(PREFIX.sub("", value)):
			found.add((line, value))
	for part in named(tree, names):
		for line, value in strings(part):
			sentence = len(re.findall(r"[A-Za-z]{2,}", value)) >= 6 and re.search(r"[a-z]{3} [a-z]", value)
			if not value.rstrip().endswith((".", HOLE)):	# a part of a longer text
				continue
			if sentence and not PREFIX.match(value) and not REMEDY.search(value):
				found.add((line, value))
	return sorted(found)


def scan(kit):
	"""(number of files read, "FILE:LINE TEXT" of every refusal without a remedy) of the kit folder KIT."""
	found, files = [], 0
	for pattern in FILES:
		for path in sorted(glob.glob(os.path.join(glob.escape(kit), *pattern.split("/")))):
			rel = os.path.relpath(path, kit).replace(os.sep, "/")
			files += 1
			with open(path, encoding="utf-8") as stream:
				found += ["%s:%d %s" % (rel, line, value[:100]) for line, value in without_remedy(stream.read(), REASONS.get(rel, ()))]
	return files, found


class Refusals(unittest.TestCase):
	def test_every_refusal_names_what_to_do(self):
		files, found = scan(KIT)
		self.assertGreater(files, len(FILES))
		self.assertEqual(found, [], "add what to do instead to each:\n" + "\n".join(found))

	# breach: 48
	def test_a_planted_refusal_without_a_way_is_found(self):
		source = ('def a():\n    return "BLOCKED: this is not allowed."\n'
		          'def b(p):\n    return ("BLOCKED (agent): only the master can do %s." % p)\n'
		          'def why(p):\n    return "%s holds the databases: only the kit writes there." % p\n')
		self.assertEqual([line for line, _ in without_remedy(source, ("why",))], [2, 4, 6])

	# breach: 48
	def test_a_planted_reason_constant_is_found(self):
		source = '"""Module."""\nWHY = "This operation is unavailable during the current run."\n'
		self.assertEqual([line for line, _ in without_remedy(source, ("WHY",))], [2])

	# breach: 48
	def test_a_label_with_a_number_is_a_refusal(self):
		source = 'def a():\n    return "BLOCKED (rule 1, agent): this is not allowed."\n'
		self.assertEqual([line for line, _ in without_remedy(source)], [2])


if __name__ == "__main__":
	unittest.main()
