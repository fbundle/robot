# robot

Experiments with LLM agents. Bare metal: plain Python (managed with uv, pydantic for settings) and any OpenAI-compatible API.

- [`robot/`](robot/): **agents that forget.** Agents survive on a grid world. Each day ends when their context fills up, and they wake with only a compressed memory and a diary. Run with game.py, watched and replayed on a web page.
