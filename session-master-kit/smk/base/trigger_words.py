"""Words of the local setting `question_trigger_words` found in a question text: a warning, never a block. Without it nothing is found."""
import re
import unicodedata


def _whole(pattern, text):
	"""A combining mark that remains after NFC is also part of its word."""
	for match in pattern.finditer(text):
		start, end = match.span()
		if start and unicodedata.category(text[start - 1]).startswith("M"):
			continue
		if end < len(text) and unicodedata.category(text[end]).startswith("M"):
			continue
		return True
	return False


def found(config, *texts):
	"""The configured words or phrases which stand whole in one of TEXTS (case ignored), in the order of the setting."""
	words = config.get("question_trigger_words")
	words = [w for w in words if isinstance(w, str) and w.strip()] if isinstance(words, list) else []
	if not words:
		return []
	texts = [unicodedata.normalize("NFC", t) for t in texts if isinstance(t, str)]
	matches = []
	for word in words:
		escaped = re.escape(unicodedata.normalize("NFC", word.strip()))
		pattern = re.compile(r"(?<!\w)%s(?!\w)" % escaped, re.I)
		if any(_whole(pattern, text) for text in texts):
			matches.append(word)
	return matches
