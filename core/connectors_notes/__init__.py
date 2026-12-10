"""Helpers for the deep-research, monitor and notes add-on features (core/features/deep_research.py, monitors.py, notes.py).

* ``net``       - SSRF-guarded HTTP fetch (http/https only, public addresses only, every redirect re-checked) and page text.
* ``websearch`` - web search that returns URLs (ddgs when installed, else DuckDuckGo's HTML page).
* ``store``     - small JSON files under data_file(...) that tests never touch.
* ``obsidian`` / ``notion`` / ``rss`` - the note and feed connectors.
* ``notes_index`` - the keyword index (core.hybrid_search.KeywordIndex) the notes are synced into.

"""
