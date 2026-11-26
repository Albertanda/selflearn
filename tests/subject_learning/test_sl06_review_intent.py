"""Exact locator regressions across languages and numeric prefixes."""
import pytest

from deeptutor.subjects.learning import query_intent, retrieval_snapshot


@pytest.mark.parametrize("text,terms,expected", [
    ("Example 10 in Chapter 1", ["example 1"], False),
    ("Article 20", ["article 2"], False),
    ("Clause 2.10", ["clause 2.1"], False),
    ("Exercise 1.2", ["exercise 1"], False),
    ("第二章 例１", ["第2章", "例1"], True),
    ("第十二章 习题三", ["第12章", "习题3"], True),
    ("第二章例1求解方程", ["第2章", "例1"], True),
    ("第21题", ["第2题"], False),
    ("déjà", ["deja"], False),
])
def test_literal_locators_preserve_identity(text, terms, expected):
    assert query_intent.contains_all(text, terms) is expected


def test_chapter_before_example_keeps_its_scope():
    groups = query_intent.exact_groups("Find Chapter 2 Example 1.")
    assert any(group["terms"] == ["example 1", "chapter 2"] for group in groups)


@pytest.mark.parametrize("query,target", [
    ("Find Chapter 2 Exercise 1.", "Chapter 2 Exercise 1"),
    ("Find Chapter 2 Question 1.", "Chapter 2 Question 1"),
    ("查看第二章例1", "第2章 例1"),
    ("第二章第1题", "第2章 第1题"),
])
def test_exact_rank_uses_chapter_and_question_identity(query, target):
    snapshot = {"units": [{"unit_id": "correct", "search_text": target},
                          {"unit_id": "wrong_chapter", "search_text": target.replace("2", "1")},
                          {"unit_id": "wrong_number", "search_text": target.replace("1", "10")} ]}
    rows, _ambiguous = retrieval_snapshot.exact_rank(snapshot, query_intent.exact_groups(query))
    assert rows and rows[0] == "correct"
    assert "wrong_number" not in rows
