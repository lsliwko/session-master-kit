"""Read routes of the Task Loop panel's scheduled tasks: the plan of the day and a typed crontab line in words."""
from smk.dashboard import shared


def get_today(_ctx, _query):
	"""The plan of the day of the scheduled tasks: empty when none is configured."""
	loop = shared.M.CONFIG.get("task_loop")
	if not (isinstance(loop, dict) and "recurring" in loop):
		return {"today": []}
	from smk.base import once, reuse
	from smk.base.binding import for_master
	from smk.upkeep import recurring_day, recurring_nudges
	try:
		with once.reads(files=True), reuse.on():	# all entries share the task replay with the live panels
			return {"today": recurring_day.today(for_master(recurring_nudges, shared.submod))}
	except Exception:
		return {"today": [], "error": "The plan of the day is unavailable"}	# fixed text: the exception detail is not exposed


def get_cron(_ctx, query):
	"""The meaning of a typed crontab line in words and its next three runs, or why it is refused."""
	from smk.upkeep import crontab
	try:
		return crontab.preview(query.get("line", [""])[0])
	except ValueError as ex:
		return {"error": str(ex)}
