"""Search indexes, usage hints and MCP transport."""


def embedding_model(settings):
	"""Use the default only for an absent setting. A saved blank selects keyword search."""
	value = settings.get("ollama_embed_model", "qwen3-embedding:4b-q8_0")
	return value.strip() if isinstance(value, str) else ""


SEMANTIC_DEFAULTS = {"semantic_docs": False, "semantic_questions": True}


def semantic_switches(settings):
	"""Return both semantic search switches. An absent one takes its default: docs stay off for speed. Only true switches on."""
	return {name: settings.get(name, default) is True for name, default in SEMANTIC_DEFAULTS.items()}
