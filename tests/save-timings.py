"""Extract scheduling hints from completed text runs without retaining test output or paths."""
import json
from pathlib import Path
import re
import sys


def collect(logs):
	"""Accept individual pack logs or a combined log, with the last observation winning."""
	times = {"default": {}, "integration": {}}
	for log in logs:
		with open(log, encoding="utf-8", errors="replace") as stream:
			for line in stream:
				file = re.fullmatch(r"PASS (test[\w.-]+\.py) \(([\d.]+) s\)", line.rstrip())
				check = re.fullmatch(r"PASS ([\w-]+): .* \(([\d.]+)s\)", line.rstrip())
				if file and (Path(__file__).parent / "default" / file[1]).is_file():
					times["default"][file[1]] = float(file[2])
				if check:
					times["integration"][check[1]] = float(check[2])
	return times


if __name__ == "__main__":
	data = collect(sys.argv[1:])
	if not all(data.values()):
		sys.exit("usage: save-timings.py DEFAULT_LOG INTEGRATION_LOG (or one combined log)")
	print(json.dumps(data, sort_keys=True, indent=1))
