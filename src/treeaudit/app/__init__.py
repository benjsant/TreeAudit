"""The application layer: what a screen asks of TreeAudit and gets back.

Between the engine (scan, duplicates, tidying, archives, index) and the
interfaces (web pages today, a desktop window next): plain Python objects in,
plain Python objects out, never HTTP nor Qt. Errors are raised as
``app.errors`` classes carrying a message written for the user; each
interface decides how to show them. Nothing here reads an audited file
except through the engine's safe readers.
"""
