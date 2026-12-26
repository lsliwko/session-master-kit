"""The open chats of the providers and their sub-agents, read on demand."""
from smk.base import timefmt
from smk.providers import discovery
from smk.session import home
from smk.session import master_lock


def live_chats():
	"""The open chats of every provider in the folders of this kit's projects, newest first; the master's own chat only when it has
	sub-agents (marked "master").
	Read only when somebody asks (status, who, the Processes panel): nothing is recorded and nobody is elected."""
	folders = {"home": home.REPO}
	if home.PROJECTS:
		folders.update({key: home.PROJECTS.folder(key) for key in home.PROJECTS.rows if key != "home"})
	master = (master_lock.read_lock() or {}).get("session_id")
	rows = []
	for p in discovery.providers():
		try:
			rows += [dict(row, provider=p.LABEL, master=row["sid"] == master) for row in p.live_chats(folders)
			         if row["sid"] != master or row["agents"]]
		except Exception:	# one provider's broken files never break status or the dashboard
			pass
	return sorted(rows, key=lambda row: row["last"], reverse=True)


def chat_facts(row):
	"""Provider, host, model and last activity of one live chat, as one line."""
	return ", ".join(x for x in (row["provider"], row["host"], row["model"], "last activity " + timefmt.format_local(row["last"])) if x)


def agent_facts(row, agent):
	"""Provider, model and last activity of one sub-agent of the chat ROW, as one line."""
	return ", ".join(x for x in (row["provider"], agent["model"], "last activity " + timefmt.format_local(agent["last"])) if x)
