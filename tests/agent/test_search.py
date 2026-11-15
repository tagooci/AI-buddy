from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent.ingestion.index import index_documents
from agent.ingestion.load import load_local
from agent.schemas import AgentError, Deadline, SourceDocument
from agent.search import lexical, semantic
from agent.search.retrieval import retrieve


@pytest.fixture
def indexed(corpus, tmp_path):
    config, engine, prefix = corpus
    folder = tmp_path / prefix
    folder.mkdir()
    file = folder / "guide.md"
    file.write_text("# Тестовое оборудование\n\nБирюзовый калибровочный экран.", encoding="utf-8")
    (tmp_path / ".hidden.md").write_text("Скрытый файл", encoding="utf-8")
    (tmp_path / "ignored.json").write_text("{}", encoding="utf-8")
    (tmp_path / "alias.md").symlink_to(file)
    embed = Mock(side_effect=lambda texts, deadline: [[1.0, 0.0] for _ in texts])
    embeddings = SimpleNamespace(embed=embed)

    def documents():
        return load_local(tmp_path, source_base_url=config.source_url_prefix)

    [document] = documents()
    assert Path(document.path).as_posix() == f"{prefix}/guide.md"
    assert document.title == "Тестовое оборудование"
    index_documents([document], config, connect=engine.begin, embeddings=embeddings)
    return config, engine, document, documents, file, embeddings


def test_reindex_is_idempotent_and_replaces_old_searchable_text(indexed):
    config, engine, old, documents, file, embeddings = indexed
    repeated = index_documents(documents(), config, connect=engine.begin, embeddings=embeddings)
    assert repeated["skipped_documents"] == 1
    embeddings.embed.assert_called_once()

    file.write_text("# Тестовое оборудование\n\nЯнтарный индикатор положения.", encoding="utf-8")
    [modified] = documents()
    assert modified.version != old.version
    index_documents([modified], config, connect=engine.begin, embeddings=embeddings)
    assert lexical.search("бирюзовый", engine.begin, config, Deadline.after(5)) == []
    matches = lexical.search("янтарный", engine.begin, config, Deadline.after(5))
    assert matches
    assert all(item.version == modified.version for item in matches)
    assert any("Янтарный индикатор" in item.content for item in matches)


def test_failed_embedding_refresh_keeps_previous_searchable_version(indexed):
    config, engine, old, _, _, _ = indexed
    modified = replace(old, content="# Замена\n\nЯнтарный индикатор.", version="new")
    broken = SimpleNamespace(embed=Mock(return_value=[]))
    with pytest.raises(AgentError) as failure:
        index_documents([modified], config, connect=engine.begin, embeddings=broken)
    assert failure.value.code == "SEARCH_UNAVAILABLE"
    matches = lexical.search("бирюзовый", engine.begin, config, Deadline.after(5))
    assert {item.version for item in matches} == {old.version}


def test_lexical_search_respects_phrase_exclusions_and_corpus_scope(indexed):
    config, engine, document, _, _, embeddings = indexed
    other = SourceDocument(
        document.path + "-other",
        "Чужая коллекция",
        "https://other.example.test/guide",
        "# Руководство\n\nБирюзовый калибровочный экран.",
        "v1",
    )
    try:
        index_documents([other], config, connect=engine.begin, embeddings=embeddings)
        matched = lexical.search(
            '"бирюзовый калибровочный экран"', engine.begin, config, Deadline.after(5)
        )
        assert {item.url for item in matched} == {document.url}
        for query in ('"бирюзовый экран"', "бирюзовый -калибровочный"):
            assert lexical.search(query, engine.begin, config, Deadline.after(5)) == []
    finally:
        from sqlalchemy import delete

        from app.models import Document

        with engine.begin() as connection:
            connection.execute(delete(Document).where(Document.path == other.path))


def test_vector_search_checks_dimensions_and_returns_scoped_sources(indexed):
    config, engine, document, _, _, _ = indexed
    semantic.ensure_index(engine.begin, config, Deadline.after(5))
    matches = semantic.search([1.0, 0.0], engine.begin, config, Deadline.after(5))
    assert {item.url for item in matches} == {document.url}
    with pytest.raises(AgentError) as failure:
        semantic.ensure_index(
            engine.begin, replace(config, embedding_dimensions=3), Deadline.after(5)
        )
    assert failure.value.code == "SEARCH_NOT_READY"


def test_hybrid_search_degrades_to_verified_text_on_model_failure(indexed):
    config, engine, document, _, _, _ = indexed
    unavailable = SimpleNamespace(
        embed=Mock(
            side_effect=AgentError("MODEL_UNAVAILABLE", "Синтетический сбой", retryable=True)
        )
    )
    matches = retrieve(["бирюзовый"], engine.begin, unavailable, config, Deadline.after(5))
    assert {item.url for item in matches} == {document.url}


def test_hybrid_search_exposes_failure_when_no_branch_has_evidence(indexed):
    config, engine, _, _, _, _ = indexed
    unavailable = SimpleNamespace(
        embed=Mock(
            side_effect=AgentError("MODEL_UNAVAILABLE", "Синтетический сбой", retryable=True)
        )
    )
    with pytest.raises(AgentError) as failure:
        retrieve(['"несуществующая фраза"'], engine.begin, unavailable, config, Deadline.after(5))
    assert failure.value.code == "MODEL_UNAVAILABLE"
    assert failure.value.retryable is True


def test_markdown_nested_sections_and_fenced_text_keep_searchable_context():
    from agent.ingestion.parse import parse

    content = (
        "Тестовое введение.\n\n# Экран\n\nКалибровка.\n\n"
        "## Настройка\n\n```text\n# Строка, а не заголовок\n\n"
        "Синтетическая строка с достаточно длинным содержимым.\n```\n\n"
        "Продолжение инструкции.\n\n## Проверка\n\nИндикатор активен.\n"
    )
    document = SourceDocument(
        "nested.md", "Инструкция", "https://kb.example.test/nested", content, "1"
    )
    chunks = parse(document, max_chars=40)
    context = {chunk.id: chunk for chunk in chunks if not chunk.searchable}
    fragments = [chunk for chunk in chunks if chunk.searchable]
    assert all(len(fragment.content) <= 40 for fragment in fragments)
    assert {fragment.section for fragment in fragments} == {
        "Инструкция",
        "Инструкция → Экран",
        "Инструкция → Экран → Настройка",
        "Инструкция → Экран → Проверка",
    }
    assert all(
        fragment.content in context[fragment.parent_section_id].content for fragment in fragments
    )
    assert any("Индикатор активен" in fragment.content for fragment in fragments)


def test_index_rejects_duplicate_paths_and_documents_without_searchable_text(corpus):
    config, engine, prefix = corpus
    embeddings = Mock()
    document = SourceDocument(
        f"{prefix}/empty.md", "Пустой", config.source_url_prefix + "empty", "", "1"
    )
    for batch in ([document, document], [document]):
        with pytest.raises(AgentError) as error:
            index_documents(batch, config, connect=engine.begin, embeddings=embeddings)
        assert error.value.code == "INVALID_REQUEST"
    embeddings.embed.assert_not_called()
