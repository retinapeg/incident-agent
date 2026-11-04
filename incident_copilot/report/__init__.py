"""Static HTML reporting for incident runs.

``report.dashboard`` turns a sequence of ``RunResult`` objects (optionally
paired with the eval cases that produced them) into one self-contained HTML
page: summary tiles, a step timeline per run and the hash-chained audit
trail with a verification badge. It reads models and never mutates them.
``report.demo`` renders the one-screen demo page from the same models and the
dashboard's helpers.
"""
