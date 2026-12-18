"""Restart watch: the dashboard restarts itself when the kit files change."""
import os
import subprocess
import sys
import time
from http.server import ThreadingHTTPServer

from smk.dashboard import shared
from smk.dashboard import snapshot_cache


_AUTO_RESTART_SECONDS = 5
_VERSION_CHECK_SECONDS = 30


def _kit_signature():
	"""The path, size and modification time of the Python files under the kit folder."""
	sig = []
	for base, dirs, files in os.walk(shared.KIT_DIR):
		dirs[:] = [d for d in dirs if d not in ("__pycache__", ".state")]
		for name in files:
			if name.endswith(".py"):
				path = os.path.join(base, name)
				try:
					st = os.stat(path)
				except OSError:
					continue
				sig.append((path, st.st_size, st.st_mtime_ns))
	return sorted(sig)


def _restart_error(ctx, target, reason):
	"""Show a failed automatic restart in the log and on the dashboard."""
	ctx["restart_error"] = "Dashboard restart for %s failed: %s" % (target, reason)
	print(ctx["restart_error"], file=sys.stderr, flush=True)


def _check_restart(command, sources=()):
	"""Compile the supplied sources without writing bytecode, then exercise startup on disk."""
	for path, _size, _mtime in sources:
		with open(path, "rb") as f:
			compile(f.read(), path, "exec")
	subprocess.run(command + ["--json"], stdout=subprocess.DEVNULL, timeout=60, check=True)


def _watch_kit_files(srv, ctx, attempted):
	"""Watch VERSION at most twice a minute and retain the existing watch for local source edits."""
	known, pending = _kit_signature(), None
	version_stamp = ctx["version_stamp"]
	latest = ctx.get("observed_version", ctx["kit_version"])
	pending_version = None
	restarting, shutting_down = ctx["restarting"], ctx["shutting_down"]
	now = time.monotonic()
	next_files, next_version = now + _AUTO_RESTART_SECONDS, now + _VERSION_CHECK_SECONDS
	while not restarting.is_set() and not shutting_down.wait(max(0, min(next_files, next_version) - time.monotonic())):
		if restarting.is_set():
			return
		now = time.monotonic()
		version = None
		installing = shared.M.install_pending()
		if now >= next_version:
			next_version = now + _VERSION_CHECK_SECONDS
			version_stamp = snapshot_cache._file_sig(*shared.M.VERSION_PATHS)
			ctx["version_stamp"] = version_stamp
			latest = shared.M.kit_version()
			ctx["observed_version"] = latest
			candidate = latest if not installing and latest not in (ctx["kit_version"], shared.M.VERSION_FALLBACK) else None
			if candidate and candidate == pending_version and candidate not in attempted:
				version = candidate
			pending_version = candidate
		if installing:
			pending = pending_version = None
		if now >= next_files:
			next_files = now + _AUTO_RESTART_SECONDS
			cur = _kit_signature()
		else:
			cur = None
		if version is None:
			if cur is None:
				continue
			if installing or latest != ctx["kit_version"] or snapshot_cache._file_sig(*shared.M.VERSION_PATHS) != version_stamp or cur == known:
				pending = None
				continue
			if cur != pending:
				pending = cur
				continue
		else:
			cur = cur if cur is not None else _kit_signature()
		error = None
		try:
			_check_restart(ctx["command"], cur if version else ())
		except (OSError, SyntaxError, ValueError, subprocess.SubprocessError) as ex:
			error = str(ex)
		if shared.M.install_pending() or snapshot_cache._file_sig(*shared.M.VERSION_PATHS) != version_stamp or _kit_signature() != cur:
			pending = pending_version = None
			continue
		if version:
			attempted.add(version)
		if error is not None:
			_restart_error(ctx, version or "changed kit files", error)
			known, pending = cur, None
			continue
		if not restarting.is_set() and not shutting_down.is_set():
			ctx["restart_version"] = version
			restarting.set()
			srv.shutdown()
		return


def _handle_server_error(srv, request, client_address):
	"""A closed browser tab is one short line, not a traceback; any other error keeps the full default report."""
	exc = sys.exc_info()[1]
	if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
		print(f"dashboard: client {client_address[0]} disconnected ({type(exc).__name__})", file=sys.stderr)
		return
	ThreadingHTTPServer.handle_error(srv, request, client_address)
