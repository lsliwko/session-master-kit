"""The saved and configured values outside their limits: named once when a master claims or the dashboard starts."""
from smk.providers import limits
from smk.providers.models import saved_settings
from smk.upkeep import nudges
from smk.usage import provider_quota


def lines(config, state):
	"""Return one line per value of CONFIG or of the saved settings of STATE that is not used."""
	try:
		settings = saved_settings(state, config)
		return (limits.ignored_limits(config, settings) + provider_quota.ignored_thresholds(config, settings)
		        + provider_quota.ignored_quotas(state) + nudges.ignored_seconds(config, settings))
	except Exception as ex:	# a start never fails over this report
		return ["saved values could not be checked: %s" % ex]


def show(config, state):
	"""Print lines()."""
	for line in lines(config, state):
		print("IGNORED: " + line, flush=True)
