"""Independent DL-03 acceptance regressions: correspondence and frozen input."""
import copy
from io import BytesIO
import uuid

import pytest

from deeptutor.subjects import (
    document_alignment as align, document_pair_sources as sources,
    document_pairs as pairs, index_publications, material_catalog, study_extract,
)
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_document_alignment import (
    _unit, _views, _sample_units, _blocks, _real_pair,
)
from tests.subject_workbench.test_document_pair_index_selection import _ready_pair, _save_text


def test_all_handout_regions_have_explicit_counterparts_and_survive_validation(monkeypatch):
    pdf, slides = _sample_units()
    views = _views(pdf, slides)
    plan = align.plan_units({'document_id': 'doc_test'}, views, pdf_blocks=_blocks())
    group = next(u for u in plan['units'] if u['relation'] == 'many_to_one')
    links = group.get('region_links', [])
    assert [(l['pdf_unit_id'], l['pptx_unit_id'], l['pdf_bbox']) for l in links] == [
        (pdf[2]['unit_id'], slides[1]['unit_id'], [0.1, 0.1, 0.9, 0.4]),
        (pdf[2]['unit_id'], slides[2]['unit_id'], [0.1, 0.5, 0.9, 0.9]),
    ]
    monkeypatch.setattr(sources, 'pair_source_views', lambda *a, **kw: views)
    result = align.validate_saved_units('subject', {'variants': []}, plan['units'], source_set_digest='dss_test')
    assert next(u for u in result if u['relation'] == 'many_to_one')['region_links'] == links


def test_crossed_unique_pages_are_matched_by_content():
    a = 'Photosynthesis light reaction chlorophyll oxygen production'
    b = 'Roman senate historical source provenance and author chronology'
    plan = align.plan_units({}, _views([_unit('pdf', 1, a), _unit('pdf', 2, b)],
                                       [_unit('pptx', 1, b), _unit('pptx', 2, a)]))
    assert plan['summary']['one_to_one'] == 2
    assert {tuple(s['physical_number'] for s in u['sources']) for u in plan['units']} == {(1, 2), (2, 1)}


@pytest.mark.parametrize('relation', ['one_to_one', 'many_to_one', 'one_to_many'])
def test_mapping_cannot_pair_two_pages_of_the_same_variant(monkeypatch, relation):
    pdf = [_unit('pdf', 1, 'first content'), _unit('pdf', 2, 'second content')]
    slide = _unit('pptx', 1, 'third content')
    views = _views(pdf, [slide])
    monkeypatch.setattr(sources, 'pair_source_views', lambda *a, **kw: views)
    malformed = [dict(logical_unit_id='bad', relation=relation, status='confirmed',
                      sources=[{**s, 'bbox': None if relation == 'one_to_one' else [0.1, 0.1, 0.8, 0.8]} for s in pdf]),
                 dict(logical_unit_id='other', relation='unmatched', status='proposed', sources=[slide])]
    with pytest.raises(WorkbenchError):
        align.validate_saved_units('s', {'variants': []}, malformed, source_set_digest='dss_test')


def test_unlocated_source_edit_invalidates_frozen_primary(wb_client, wb_subject, no_worker):
    pdf, pptx, doc = _ready_pair(wb_client, wb_subject)
    record = material_catalog.find_material(wb_subject.subject_id, pdf['material_id'])[0]
    manifest = index_publications.manifest_row(wb_subject.subject_id, record)
    pairs.verify_manifest(wb_subject.subject_id, [manifest])
    _save_text(wb_subject, pptx, 'The secondary human correction changes evidence.')
    with pytest.raises(WorkbenchError):
        pairs.verify_manifest(wb_subject.subject_id, [manifest])
    assert not pairs.publication_current(wb_subject.subject_id, record, manifest)


def test_read_and_plan_share_source_identity_and_stale_state(wb_client, wb_subject, no_worker):
    doc = _real_pair(wb_client, wb_subject)
    sid = wb_subject.subject_id
    base = f'/api/v1/subjects/{sid}/document-pairs/{doc["document_id"]}'
    before = wb_client.get(base + '/sources').json()
    plan = wb_client.post(base + '/alignment/plan', json={
        'request_id': str(uuid.uuid4()), 'expected_revision': doc['collection_revision'],
        'expected_document_revision': doc['revision'], 'expected_alignment_revision': None,
    }).json()
    assert before['source_set_digest'] == plan['alignment']['source_set_digest']
    saved = wb_client.put(base + '/alignment', json={
        'request_id': str(uuid.uuid4()), 'expected_revision': plan['collection_revision'],
        'expected_document_revision': plan['document']['revision'],
        'expected_alignment_revision': plan['alignment']['revision'],
        'source_set_digest': plan['alignment']['source_set_digest'],
        'units': plan['alignment']['units'], 'confirm': True,
    })
    assert saved.status_code == 200, saved.text
    secondary = next(v for v in doc['variants'] if v['format'] == 'pptx')
    record = material_catalog.find_material(sid, secondary['material_id'])[0]
    _save_text(wb_subject, record, 'edited human text without a page locator')
    current = wb_client.get(base).json()
    assert current['alignment']['stale'] is True
    assert current['state'] == 'stale'


@pytest.mark.parametrize('units,confirm', [([None], False), ([{}], False), ([], 'false')])
def test_alignment_bad_payload_is_readable_client_error(wb_client, wb_subject, no_worker, units, confirm):
    doc = _real_pair(wb_client, wb_subject)
    response = wb_client.put(f'/api/v1/subjects/{wb_subject.subject_id}/document-pairs/{doc["document_id"]}/alignment', json={
        'request_id': str(uuid.uuid4()), 'expected_revision': doc['collection_revision'],
        'expected_document_revision': doc['revision'], 'expected_alignment_revision': 'unused',
        'source_set_digest': 'unused', 'units': units, 'confirm': confirm,
    })
    assert response.status_code in (400, 422), response.text
    assert response.json()['error']['message']


def test_implicit_study_selection_excludes_unavailable_pair(wb_client, wb_subject, no_worker):
    pdf, pptx, doc = _ready_pair(wb_client, wb_subject)
    pairs.update_document(wb_subject.subject_id, doc['document_id'], request_id=str(uuid.uuid4()),
                          expected_revision=doc['collection_revision'], expected_document_revision=doc['revision'],
                          relationship='different_revision')
    assert not {pdf['material_id'], pptx['material_id']} & {
        r['material_id'] for r in study_extract.material_records(wb_subject.subject_id, None)}


def test_group_link_duplicates_and_overlaps_rejected(monkeypatch):
    pdf, slides = _sample_units(); views = _views(pdf, slides)
    monkeypatch.setattr(sources, 'pair_source_views', lambda *a, **kw: views)
    units = align.plan_units({}, views, pdf_blocks=_blocks())['units']
    group = next(u for u in units if u['relation'] == 'many_to_one')
    assert len(group.get('region_links', [])) == 2
    group['region_links'][1]['pdf_bbox'] = group['region_links'][0]['pdf_bbox']
    with pytest.raises(WorkbenchError):
        align.validate_saved_units('s', {'variants': []}, units, source_set_digest='dss_test')


def test_nested_shapes_and_table_text_are_available_for_alignment(tmp_path):
    from pptx import Presentation
    from pptx.util import Inches
    deck = Presentation(); slide = deck.slides.add_slide(deck.slide_layouts[6])
    group = slide.shapes.add_group_shape()
    group.shapes.add_textbox(Inches(1), Inches(1), Inches(3), Inches(1)).text = 'Grouped source content'
    table = slide.shapes.add_table(1, 1, Inches(1), Inches(3), Inches(3), Inches(1)).table
    table.cell(0, 0).text = 'Table evidence'
    path = tmp_path / 'group.pptx'; deck.save(path)
    assert 'Grouped source content' in sources._pptx_structural_text(path)[1]
    assert 'Table evidence' in sources._pptx_structural_text(path)[1]


def test_alignment_computation_limit_is_explicit_and_does_not_silently_truncate(monkeypatch):
    monkeypatch.setattr(align, 'MAX_SCORE_PAIRS', 1)
    with pytest.raises(WorkbenchError):
        align.plan_units({}, _views([_unit('pdf', 1, 'a'), _unit('pdf', 2, 'b')], [_unit('pptx', 1, 'a')]))


def test_primary_switch_filters_learning_refs_and_retrieval_nodes_but_keeps_history(wb_client, wb_subject, no_worker):
    from types import SimpleNamespace
    from deeptutor.subjects import material_reader, material_text, source_anchors, study_extract, uploads
    from deeptutor.subjects.learning import concepts
    sid = wb_subject.subject_id
    pdf, pptx, doc = _ready_pair(wb_client, wb_subject)
    record = material_catalog.find_material(sid, pdf['material_id'])[0]
    effective = material_text.resolve_material_text(sid, pdf['material_id'], record=record)
    block = study_extract._copy_block(record, effective['blocks'][0])
    block.update(text_revision=effective['text_revision'], effective_text_signature=effective['effective_text_signature'])
    anchor = source_anchors.build_anchor(sid, record, block, block['text'], user_edited=True)
    manifest = index_publications.manifest_row(sid, record)
    index_publications.publish(sid, 'study', [manifest], generation='frozen')
    index_publications.publish(sid, 'retrieval', [manifest], generation='frozen')
    pairs.change_primary(sid, doc['document_id'], request_id=str(uuid.uuid4()),
                         expected_revision=doc['collection_revision'], expected_document_revision=doc['revision'],
                         primary_variant_id=next(v['variant_id'] for v in doc['variants'] if v['format']=='pptx'))
    assert material_reader.get_material(sid, pdf['material_id'])[0]['index_state'] == 'stale'
    ref = {'material_id': pdf['material_id'], 'material_revision': record['revision'],
           'source_sha256': record['sha256'], 'text_revision': effective['text_revision'],
           'block_id': block['id'], 'quote': block['text']}
    assert concepts._current_ref(sid, ref)['validity'] == 'stale'
    nodes = [SimpleNamespace(metadata={'material_id': pdf['material_id']})]
    assert index_publications.filter_nodes(uploads.kb_paths(sid, record['kb_name'])[0], nodes) == []
    history = source_anchors.resolve_anchor(sid, anchor)
    assert history['block_text'] == block['text']


def test_retry_gate_rejects_changed_secondary_text(wb_client, wb_subject, no_worker):
    from deeptutor.subjects import study_index, material_text
    sid = wb_subject.subject_id
    pdf, pptx, doc = _ready_pair(wb_client, wb_subject)
    record = material_catalog.find_material(sid, pdf['material_id'])[0]
    effective = material_text.resolve_material_text(sid, pdf['material_id'], record=record)
    source = {'material_id': pdf['material_id'], 'material_revision': record['revision'],
              'sha256': record['sha256'], 'text_revision': effective['text_revision'],
              'effective_text_signature': effective['effective_text_signature'],
              **pairs.pair_fields_for_record(sid, record)}
    job = {'source_set': [source], 'metadata': {}}
    study_index._validate_preparation_sources(sid, job)
    _save_text(wb_subject, pptx, 'changed source evidence')
    with pytest.raises(WorkbenchError):
        study_index._validate_preparation_sources(sid, job)
