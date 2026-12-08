"""Read-only reconciliation for an interrupted, explicitly approved document fill.

This helper does not reset jobs or write documents. Operators must independently
verify the original text hash, current target, and embedded media before using a
returned prefix to construct a remaining-only batch. Divergence is never guessed.
"""
from __future__ import annotations


def verified_prefix(original: str, current: str, answers: list[str]) -> int:
    anchor = '[Answer Here]'
    if (not isinstance(original, str) or not isinstance(current, str)
            or not answers or original.count(anchor) != len(answers)
            or any(not isinstance(answer, str) or not answer or anchor in answer for answer in answers)):
        raise ValueError('invalid original answer mapping')
    matches = [0] if current == original else []
    expected = original
    for sequence, answer in enumerate(answers, start=1):
        expected = expected.replace(anchor, answer, 1)
        if current == expected:
            matches.append(sequence)
    if len(matches) != 1:
        raise ValueError('current text does not match one exact approved prefix; resume refused')
    return matches[0]
