"""Response cache for model calls using canonical keys (sample, image hash, model, prompt, glossary, rules).

Records cache hit/miss status so callers preserve local run provenance and publish MLflow traces only on misses.
"""
