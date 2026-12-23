"""Expected failures that callers can handle without terminating the process."""


class KitError(Exception):
	"""A command failure with an optional diagnostic and a numeric exit status."""

	def __init__(self, message="", code=1):
		"""Keep the diagnostic separate from the exit status."""
		super().__init__(message)
		self.code = code


class UnknownProject(ValueError):
	"""A selected project that the configuration does not register."""
