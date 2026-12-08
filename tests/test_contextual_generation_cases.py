import json

from docx import Document

from worksheet_core.parser import analyze_docx
from worksheet_core.generation import generate_drafts
from worksheet_core.document_operations import DocumentOperationHandler


def test_interleaved_paragraph_table_slots_follow_document_order(tmp_path):
    document = Document()
    document.add_paragraph('First question')
    document.add_paragraph('[Answer Here]')
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = 'Question'
    table.cell(0, 1).text = 'Answer'
    table.cell(1, 0).text = 'Middle question'
    table.cell(1, 1).text = '[Answer Here]'
    document.add_paragraph('Last question')
    document.add_paragraph('[Answer Here]')
    source = tmp_path / 'interleaved.docx'
    document.save(source)
    analysis = analyze_docx(source)
    assert [slot.location.kind for slot in analysis.answer_slots] == ['paragraph', 'table_cell', 'paragraph']
    assert ['First' in analysis.answer_slots[0].prompt, 'Middle' in analysis.answer_slots[1].prompt, 'Last' in analysis.answer_slots[2].prompt] == [True, True, True]
    assert analysis.as_dict() == analyze_docx(source).as_dict()


def test_provider_receives_source_context_for_multiple_distinct_questions(tmp_path):
    document = Document()
    passage = 'In the Café trial, the covered seed grew 17 mm; the uncovered seed grew 3 mm.'
    document.add_paragraph(passage)
    questions = ['Which seed grew more?', 'How much did the uncovered seed grow?', 'Name the trial.']
    for question in questions:
        document.add_paragraph(question)
        document.add_paragraph('[Answer Here]')
    document.add_paragraph('[Paste Image Here: seed photograph]')
    source = tmp_path / 'context.docx'
    document.save(source)
    analysis = analyze_docx(source)
    class ContextProvider:
        def complete_json(self, messages):
            request = json.loads(messages[-1]['content'])
            assert len(request['answer_slots']) == 3
            assert [slot['question'] for slot in request['answer_slots']] == questions
            assert all(passage in slot['context'] for slot in request['answer_slots'])
            return {'answers': [{'slot_id': slot['slot_id'], 'answer': answer} for slot, answer in zip(request['answer_slots'], ['The covered seed.', '3 mm.', 'Café trial.\nCovered and uncovered seeds.'])]}
    drafts = generate_drafts(ContextProvider(), analysis, 'direct', '')
    assert [draft['answer'] for draft in drafts] == ['The covered seed.', '3 mm.', 'Café trial.\nCovered and uncovered seeds.']
    assert len(analysis.ignored_image_requests) == 1


def test_queued_generation_preserves_document_context(tmp_path):
    from app.main import create_app
    from fastapi.testclient import TestClient
    document = Document()
    document.add_paragraph('The Lumen experiment produced violet crystals after 9 hours.')
    for question in ('What crystals formed?', 'How long did it take?'):
        document.add_paragraph(question)
        document.add_paragraph('[Answer Here]')
    source = tmp_path / 'queued.docx'
    document.save(source)
    received = []
    class Provider:
        def complete_json(self, messages):
            received.append(json.loads(messages[-1]['content']))
            return {'answers': [{'slot_id': slot['slot_id'], 'answer': 'Reviewed context answer'} for slot in received[-1]['answer_slots']]}
    root = tmp_path / 'data'
    app = create_app(root, admin_password='test')
    client = TestClient(app)
    client.post('/login', data={'password': 'test'})
    job = client.post('/api/jobs/upload', files={'file': ('source.docx', source.read_bytes())}).json()['id']
    for kind in ('analyze', 'generate'):
        assert client.post(f'/api/jobs/{job}/{kind}', json={}).status_code == 202
        operation = app.state.store.operations.claim_next('worker', lease_seconds=30)
        DocumentOperationHandler(root, provider=Provider())(operation)
        app.state.store.operations.complete(operation.id, 'worker')
    assert len(received[0]['answer_slots']) == 2
    assert all('violet crystals after 9 hours' in slot['context'] for slot in received[0]['answer_slots'])


def test_noncanonical_markers_are_not_normalized_to_automatic_anchors(tmp_path):
    document = Document()
    document.add_paragraph('Explain')
    document.add_paragraph('[ answer HERE ]')
    source = tmp_path / 'variant.docx'
    document.save(source)
    assert analyze_docx(source).answer_slots[0].placeholder == '[ answer HERE ]'
