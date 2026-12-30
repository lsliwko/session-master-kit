"""Previous package path of the ledger's decision exports."""
import sys

if __name__ == "smk.upkeep.question_topics":
	from smk.ledger import question_topics
	sys.modules[__name__] = question_topics
else:
	# An older starter can still run this file in its own namespace during an update.
	from smk.base.entry import load
	load(globals(), "smk.ledger.question_topics")
