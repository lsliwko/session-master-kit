"""Validate question topics and export their recorded decisions to Markdown."""
from pathlib import Path
import re
import sys


def topic_arg(value):
	"""Return a single-line topic label. An empty label removes the topic."""
	if not isinstance(value, str) or len(value.strip()) > 120 or len(value.splitlines()) > 1 or "\0" in value:
		sys.exit("Topic must be a single line of up to 120 characters.")
	return value.strip()


def _literal(text):
	"""Escape Markdown punctuation that could turn a topic or message into active markup."""
	return re.sub(r"([\\`*_{}\[\]<>()#+.!|&~>-])", r"\\\1", text)


def _decisions(threads, topic, project):
	"""Render answered turns with their prompts, omitting pending turns and supersession notices."""
	lines = ["# Decisions for " + _literal(topic), "", "Project " + _literal(project)]
	count = 0
	for n, thread in sorted(threads.items()):
		prompt = None
		titled = False
		for message in thread["messages"]:
			if message.get("superseded"):
				continue
			if message["side"] == thread["starter"]:
				prompt = message
				continue
			if prompt is None:
				continue
			if not titled:
				lines.extend(("", f"## Q{n} " + _literal(thread["title"])))
				titled = True
			lines.extend(("", "**Question**", ""))
			lines.extend("> " + _literal(line) for line in prompt["text"].splitlines())
			label = "Decision" + (" · " + _literal(message["time"]) if message["time"] else "")
			lines.extend(("", "**" + label + "**", ""))
			lines.extend("> " + _literal(line) for line in message["text"].splitlines())
			count += 1
			prompt = None
	if not count:
		lines.extend(("", "No decisions recorded yet."))
	return "\n".join(lines) + "\n", count


def export(n, revision=None):
	"""Export a topic identified by one conversation to a new file at the project root."""
	ledger = M._submod("ledger")
	if not ledger.ledger_mode():
		sys.exit("Topic exports need the ledger. Run master.py ledger-import first.")
	ledger.master_only_write("topic decisions")
	# Archiving publishes the archive before replacing the active ledger. Prefer active copies.
	active = ledger.question_threads(ledger.ledger_events(False))
	threads = ledger.question_threads(ledger.archived_question_events())
	threads.update(active)
	seed = threads.get(n)
	if seed is None or not seed["topic"]:
		sys.exit(f"Q{n} has no topic to export.")
	if revision is not None and seed["revision"] != revision:
		sys.exit(f"Q{n} changed. Check its topic before exporting.")
	topic = seed["topic"]
	root = Path(M.PROJECT).resolve()
	def owner(thread):
		"""Use the registry key when available and the display label for single-project ledgers."""
		return thread.get("project_id") or thread["project"] or root.name

	project = owner(seed)
	group = {qid: thread for qid, thread in threads.items()
	         if thread["topic"] == topic and owner(thread) == project}
	markdown, count = _decisions(group, topic, project)
	stem = f"decisions-Q{min(group)}"
	suffix = ""
	number = 1
	while True:
		path = root / (stem + suffix + ".md")
		try:
			handle = path.open("x", encoding="utf-8", newline="\n")
		except FileExistsError:
			number += 1
			suffix = f"-{number}"
			continue
		try:
			with handle:
				handle.write(markdown)
		except OSError:
			path.unlink(missing_ok=True)
			raise
		return {"path": path.name, "decisions": count, "message": f"Exported {count} decisions to {path.name}"}
