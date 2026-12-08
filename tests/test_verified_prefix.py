import pytest

from scripts.resume_approved_google_doc import verified_prefix


def test_reconciliation_accepts_only_exact_ordered_prefixes():
    source = 'Q1\n[Answer Here]\nQ2\n[Answer Here]\nQ3\n[Answer Here]'
    answers = ['First ✓', 'Second answer', 'Third answer']
    current = source
    assert verified_prefix(source, current, answers) == 0
    for index, answer in enumerate(answers):
        current = current.replace('[Answer Here]', answer, 1)
        assert verified_prefix(source, current, answers) == index + 1
    wrong = source.replace('Q3\n[Answer Here]', 'Q3\nSecond answer')
    with pytest.raises(ValueError, match='exact approved prefix'):
        verified_prefix(source, wrong, answers)
    with pytest.raises(ValueError, match='exact approved prefix'):
        verified_prefix(source, source + 'User edit', answers)


def test_reconciliation_rejects_bad_original_mapping():
    with pytest.raises(ValueError, match='mapping'):
        verified_prefix('[Answer Here]', '[Answer Here]', ['one', 'two'])
    with pytest.raises(ValueError, match='mapping'):
        verified_prefix('[Answer Here]', '[Answer Here]', ['[Answer Here]'])
