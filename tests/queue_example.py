"""Example answer of GET /api/v2/queue for the checks of the panel "Machines and queue"."""
import copy
import math
import datetime


def _iso(seconds_ago):
	"""The local time SECONDS_AGO, with its zone."""
	return (datetime.datetime.now().astimezone() - datetime.timedelta(seconds=seconds_ago)).isoformat(timespec="seconds")


def _machine(name, label, state, reason, **fields):
	"""One machine; FIELDS replace the defaults of an idle one."""
	return dict(dict(name=name, label=label, kind="ssh", state=state, reason=reason, last_seen=_iso(5), tags=["linux"], cpus=8, load1=0.4, max_load=8,
	                 mem_total_gb=16, mem_free_gb=12.5, disk_free_gb=180, min_disk_gb=20, slots=2, slots_used=0, last_resort=False, running=[]), **fields)


def _job(number, title, state, **fields):
	"""One job; FIELDS replace the defaults of a waiting one."""
	return dict(dict(id=number, title=title, project="Demo project", task=None, agent=None, state=state, machine=None, allowed=["box", "desk"], refused=[],
	                 needs=[], cpus=2, mem_gb=2, priority=0, after=[], waiting_for=None, position=None, attempt=1, exit_code=None, added=_iso(900),
	                 started=None, ended=None, expected_s=None, log_tail=None), **fields)


def _agent(number, title, **fields):
	"""One waiting agent job; FIELDS replace the defaults."""
	return dict(dict(id=number, kind="agent", title=title, project="Demo project", task=None, job=title, providers=["claude"], when=[], why="", priority=0,
	                 held=False, by_hand=False, base_pinned=False), **fields)


def _wave(base, size, shift=0, points=120):
	return [None if 40 <= i < 46 else round(max(0.0, base + size * math.sin((i + shift) / 9)), 3) for i in range(points)]


def use():
	"""The object of GET /queue/metrics: two machines, one with a gap, two disks and a finding."""
	def disk(name, kind, shift):
		return dict(name=name, kind=kind, riops=_wave(300, 250, shift), wiops=_wave(40, 30, shift + 7), read_kbs=_wave(4000, 3000, shift),
		            write_kbs=_wave(1500, 1200, shift + 7))

	def machine(name, disks, findings, shift):
		return dict(name=name, busy=_wave(0.55, 0.4, shift), disk=_wave(0.2, 0.2, shift + 20), memory=_wave(0.45, 0.1, shift + 40), disks=disks,
		            jobs=[{"title": "job 11 Test pack, Python 3.12", "from": 50, "to": 119}, {"title": "job 9 Nightly check", "from": 5, "to": 30}],
		            used_h=61.5, have_h=96, idle_waiting_h=12.3, findings=findings)

	return dict(range="1h", points=120, machines=[
		machine("box", [disk("nvme0n1", "SSD", 3)], ["14:05 slow disk SD card mmcblk0: 460 ms per operation, disk 90 % busy"], 0),
		machine("desk", [], [], 30)])


def queue():
	"""Five machines (one per state) and jobs of every state."""
	machines = [
		_machine("box", "Test box", "busy", "All places are used.", slots_used=2, running=[11, 12], load1=6.8),
		_machine("desk", "Desk computer", "online", "Ready for work.", kind="local"),
		_machine("mini", "Old mini", "over_limit", "The disk is too full: 8 GB free, 20 GB needed.", cpus=4, max_load=3, load1=1.1, disk_free_gb=8,
		         mem_total_gb=8, mem_free_gb=3.5, last_resort=True),
		_machine("shelf", "Shelf laptop", "offline", "Does not answer.", last_seen=_iso(7200)),
		_machine("spare", "Spare tower", "paused", "Paused by you."),
	]
	jobs = [
		_job(14, "Long soak run", "waiting", position=3, task=41, waiting_for="a place on a machine that may run it", allowed=["box"],
		     refused=[dict(machine="desk", why="it needs Linux")]),
		_job(13, "Test pack, Python 3.15", "waiting", position=1, waiting_for="job 11 to finish"),
		_job(15, "Speed measurement", "waiting", position=2, waiting_for="a quiet machine", allowed=[]),
		_job(11, "Test pack, Python 3.12", "running", machine="box", started=_iso(240), expected_s=600, task=40),
		_job(12, "Browser checks", "copying", machine="box", started=_iso(20), attempt=2),
		_job(9, "Nightly check", "done", machine="desk", started=_iso(5000), ended=_iso(4700), exit_code=0),
		_job(10, "Page checks", "failed", machine="desk", started=_iso(1500), ended=_iso(1200), exit_code=1),
		_job(8, "Old mini trial", "lost", machine="mini", started=_iso(9000), ended=_iso(8000)),
		_job(7, "Dropped run", "cancelled", ended=_iso(9500)),
	]
	agents = [
		_agent(21, "parser-fix", why="load 11.8 with 1 young agent, limit 11", task=42, providers=["claude", "gpt"]),
		_agent(22, "Look at the measurement", kind="next", job=None, providers=[], why="waits for T42"),
		_agent(23, "parser-review", why="held: by hand", held=True, by_hand=True, task=42),
		_agent(24, "docs-check", why="held: the brief changed since it was queued", held=True, task=43),
	]
	return copy.deepcopy(dict(use=use(), now=_iso(0), paused=False, service=True, machines=machines, jobs=jobs, agents=dict(enabled=True, hold=None, rows=agents), counts=dict(waiting=3, running=2, done_24h=1, failed_24h=1)))
