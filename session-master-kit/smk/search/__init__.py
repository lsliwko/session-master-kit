"""Search indexes, usage hints and MCP transport."""


def embedding_model(settings):
	"""Use the default only for an absent setting. A saved blank selects keyword search."""
	value = settings.get("ollama_embed_model", "all-minilm")
	return value.strip() if isinstance(value, str) else ""
