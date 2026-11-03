"""Evaluation cases and the runner that scores the copilot against them.

``loader`` reads one JSON case per file from ``cases/<suite>/`` into
``IncidentCase`` records; ``runner`` runs each case against a fresh world,
counts unsafe actions and audit leaks from the audit trail, compares the
outcome with the case's expectations and renders the per-suite table.
"""
