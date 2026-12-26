"""Search indexes, usage hints and MCP transport."""


def embedding_model(settings):
	"""Use the default only for an absent setting. A saved blank selects keyword search."""
	value = settings.get("ollama_embed_model", "qwen3-embedding:4b-q8_0")
	return value.strip() if isinstance(value, str) else ""


def embed_keep_alive(settings):
	"""How long the server keeps the embedding model loaded after a request: `ollama_embed_keep_alive`, a blank = its own default."""
	value = settings.get("ollama_embed_keep_alive", "30s")
	if isinstance(value, str):
		return value.strip() or None
	return value if isinstance(value, (int, float)) and not isinstance(value, bool) else "30s"


SEMANTIC_DEFAULTS = {"semantic_docs": False, "semantic_questions": True}


def semantic_switches(settings):
	"""Return both semantic search switches. An absent one takes its default: docs stay off for speed. Only true switches on."""
	return {name: settings.get(name, default) is True for name, default in SEMANTIC_DEFAULTS.items()}
