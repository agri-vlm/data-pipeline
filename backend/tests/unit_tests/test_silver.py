import duckdb
import pytest

from src.ingestion.silver import SILVER_FIELDS, SilverTransformer


@pytest.fixture
def connection():
    with duckdb.connect() as connection:
        yield connection


def rows_as_dicts(relation: duckdb.DuckDBPyRelation) -> list[dict]:
    columns = relation.columns
    return [dict(zip(columns, row, strict=True)) for row in relation.fetchall()]


def test_qa_only_transform_trims_preserves_leading_zeros_and_sets_null_for_unmapped(connection):
    qa = connection.sql(
        """
        SELECT * FROM (VALUES
            (' 001 ', ' 00042.jpg ', '  What disease?  ', '  Leaf blight  ', ' group-1 '),
            ('002', '00043.jpg', 'Healthy?', 'Yes', '   ')
        ) AS t(qid, img, q, a, grp)
        """
    )
    usable, quarantine = SilverTransformer().transform(
        qa,
        {
            "qa_id": "qid",
            "image_id": "img",
            "question_text": "q",
            "answer": "a",
            "split_group_id": "grp",
        },
        None,
        {},
    )

    assert usable.columns == [*SILVER_FIELDS, "source_row"]
    assert [str(col_type) for col_type in usable.types[:-1]] == ["VARCHAR"] * len(SILVER_FIELDS)
    assert quarantine.columns == [*SILVER_FIELDS, "source_row", "reason"]
    assert rows_as_dicts(quarantine) == []

    result = rows_as_dicts(usable)
    assert len(result) == 2
    assert result[0]["qa_id"] == "001"
    assert result[0]["image_id"] == "00042.jpg"
    assert result[0]["question_text"] == "What disease?"
    assert result[0]["answer"] == "Leaf blight"
    assert result[0]["split_group_id"] == "group-1"
    assert result[0]["crop"] is None
    assert result[0]["disease"] is None
    assert result[0]["group_key"] is None
    assert result[0]["source_row"] == 1

    assert result[1]["qa_id"] == "002"
    assert result[1]["split_group_id"] is None
    assert result[1]["source_row"] == 2


def test_empty_qa_relation_preserves_canonical_varchar_schema(connection):
    qa = connection.sql("SELECT NULL::VARCHAR AS q, NULL::VARCHAR AS a WHERE false")
    usable, quarantine = SilverTransformer().transform(qa, {"question_text": "q", "answer": "a"}, None, {})

    assert usable.columns == [*SILVER_FIELDS, "source_row"]
    assert [str(col_type) for col_type in usable.types[:-1]] == ["VARCHAR"] * len(SILVER_FIELDS)
    assert quarantine.columns == [*SILVER_FIELDS, "source_row", "reason"]
    assert usable.fetchall() == []
    assert quarantine.fetchall() == []


def test_quarantines_missing_qa_and_duplicate_nonempty_qa_ids(connection):
    qa = connection.sql(
        """
        SELECT * FROM (VALUES
            ('Q1', 'What?', 'Blight'),
            ('Q1', 'Where?', 'Leaf'),
            ('  ', 'No id 1?', 'Ok'),
            (NULL, 'No id 2?', 'Ok'),
            ('Q2', '   ', 'Has answer'),
            ('Q3', 'Has question', NULL),
            ('Q4', '', '')
        ) AS t(qid, q, a)
        """
    )
    usable, quarantine = SilverTransformer().transform(
        qa,
        {"qa_id": "qid", "question_text": "q", "answer": "a"},
        None,
        {},
    )

    usable_rows = rows_as_dicts(usable)
    assert [row["source_row"] for row in usable_rows] == [3, 4]
    assert [row["qa_id"] for row in usable_rows] == [None, None]

    quarantine_rows = rows_as_dicts(quarantine)
    assert [(row["source_row"], row["reason"]) for row in quarantine_rows] == [
        (1, "duplicate qa_id"),
        (2, "duplicate qa_id"),
        (5, "missing question_text"),
        (6, "missing answer"),
        (7, "missing question_text; missing answer"),
    ]


def test_metadata_join_fills_missing_fields_and_quarantines_join_errors_without_multiplication(connection):
    qa = connection.sql(
        """
        SELECT * FROM (VALUES
            ('01', '001.jpg', 'Q1', 'A1', NULL, 'blight'),
            ('02', '002.jpg', 'Q2', 'A2', 'rice', 'rust'),
            ('03', '003.jpg', 'Q3', 'A3', 'corn', NULL),
            ('04', '999.jpg', 'Q4', 'A4', NULL, NULL),
            ('05', NULL, 'Q5', 'A5', NULL, NULL),
            ('06', '004.jpg', 'Q6', 'A6', NULL, NULL)
        ) AS t(qid, img, q, a, crop, disease)
        """
    )
    metadata = connection.sql(
        """
        SELECT * FROM (VALUES
            (' 001.jpg ', ' tomato ', ' blight ', ' grp-a '),
            ('002.jpg', 'rice', 'rust', 'grp-b'),
            ('003.jpg', 'wheat', 'mildew', 'grp-c'),
            ('004.jpg', 'tea', 'spot', 'grp-d'),
            ('004.jpg', 'tea', 'spot', 'grp-d')
        ) AS m(photo_id, plant, condition, grp)
        """
    )
    usable, quarantine = SilverTransformer().transform(
        qa,
        {
            "qa_id": "qid",
            "image_id": "img",
            "question_text": "q",
            "answer": "a",
            "crop": "crop",
            "disease": "disease",
        },
        metadata,
        {
            "image_id": "photo_id",
            "crop": "plant",
            "disease": "condition",
            "split_group_id": "grp",
        },
        qa_key="img",
        metadata_key="photo_id",
    )

    usable_rows = rows_as_dicts(usable)
    quarantine_rows = rows_as_dicts(quarantine)
    # Total rows must equal input QA rows (no row multiplication).
    assert len(usable_rows) + len(quarantine_rows) == 6

    assert [(row["source_row"], row["crop"], row["disease"], row["split_group_id"]) for row in usable_rows] == [
        (1, "tomato", "blight", "grp-a"),
        (2, "rice", "rust", "grp-b"),
    ]
    assert [(row["source_row"], row["reason"]) for row in quarantine_rows] == [
        (3, "conflicting crop"),
        (4, "missing metadata match"),
        (5, "missing metadata match"),
        (6, "ambiguous metadata match"),
    ]


def test_duplicate_qa_ids_after_metadata_join_are_quarantined(connection):
    qa = connection.sql("SELECT * FROM (VALUES ('a', 'Q1', 'A'), ('b', 'Q2', 'B')) AS t(img, q, a)")
    metadata = connection.sql("SELECT * FROM (VALUES ('a', '001'), ('b', '001')) AS t(img, id)")
    accepted, rejected = SilverTransformer().transform(
        qa,
        {"image_id": "img", "question_text": "q", "answer": "a"},
        metadata,
        {"image_id": "img", "qa_id": "id"},
        qa_key="img",
        metadata_key="img",
    )
    assert accepted.fetchall() == []
    assert rejected.select("reason").fetchall() == [("duplicate qa_id",)] * 2


def test_untrusted_source_headers_are_quoted_safely(connection):
    qa = connection.sql(
        '''
        SELECT 'Q1' AS "id; DROP TABLE x--",
               '007.jpg' AS "img ""quoted""",
               'Question?' AS "q col",
               'Answer!' AS "a'col"
        '''
    )
    metadata = connection.sql(
        '''
        SELECT '007.jpg' AS "meta ""id""",
               'tomato' AS "crop; SELECT 1"
        '''
    )
    usable, quarantine = SilverTransformer().transform(
        qa,
        {
            "qa_id": "id; DROP TABLE x--",
            "image_id": 'img "quoted"',
            "question_text": "q col",
            "answer": "a'col",
        },
        metadata,
        {
            "image_id": 'meta "id"',
            "crop": "crop; SELECT 1",
        },
        qa_key='img "quoted"',
        metadata_key='meta "id"',
    )

    assert quarantine.fetchall() == []
    rows = rows_as_dicts(usable)
    assert len(rows) == 1
    assert rows[0]["qa_id"] == "Q1"
    assert rows[0]["image_id"] == "007.jpg"
    assert rows[0]["crop"] == "tomato"


def test_validation_rejects_invalid_mappings(connection):
    qa = connection.sql("SELECT 'Q' AS q, 'A' AS a, '1.jpg' AS img")
    metadata = connection.sql("SELECT '1.jpg' AS img, 'rice' AS crop")
    transformer = SilverTransformer()

    with pytest.raises(ValueError, match="question_text"):
        transformer.transform(qa, {"answer": "a"}, None, {})

    with pytest.raises(ValueError, match="answer"):
        transformer.transform(qa, {"question_text": "q"}, None, {})

    with pytest.raises(ValueError, match="Unknown canonical QA fields"):
        transformer.transform(qa, {"question_text": "q", "answer": "a", "bogus": "q"}, None, {})

    with pytest.raises(ValueError, match="Missing QA source columns"):
        transformer.transform(qa, {"question_text": "missing", "answer": "a"}, None, {})

    with pytest.raises(ValueError, match="metadata_columns requires a metadata relation"):
        transformer.transform(qa, {"question_text": "q", "answer": "a"}, None, {"image_id": "img"})

    with pytest.raises(ValueError, match="image_id"):
        transformer.transform(
            qa, {"question_text": "q", "answer": "a"}, metadata, {"image_id": "img"}, metadata_key="img"
        )

    with pytest.raises(ValueError, match="image_id"):
        transformer.transform(
            qa, {"question_text": "q", "answer": "a", "image_id": "img"}, metadata, {"crop": "crop"}, qa_key="img"
        )

    with pytest.raises(ValueError, match="Missing metadata source columns"):
        transformer.transform(
            qa,
            {"question_text": "q", "answer": "a", "image_id": "img"},
            metadata,
            {"image_id": "img", "crop": "nope"},
            qa_key="img",
            metadata_key="img",
        )


def test_custom_keys_preserve_image_id_and_quarantine_ambiguous_or_blank_matches(connection):
    qa = connection.sql('''
        SELECT *, 'Which crop?' AS q, 'Rice' AS a FROM (VALUES
            ('a.png', '001'), ('b.png', ' 001 '), ('c.png', '1'), ('d.png', ' '), ('e.png', '002')
        ) AS qa(img, "leaf ""ref""")
    ''')
    labels = connection.sql("""
        SELECT * FROM (VALUES ('001', 'Rice'), ('002', 'Corn'), (' 002 ', 'Rice'), (' ', 'Tea'))
            AS m("lookup; key", crop)
    """)
    accepted, rejected = SilverTransformer().transform(
        qa,
        {"question_text": "q", "answer": "a", "image_id": "img"},
        labels,
        {"crop": "crop"},
        qa_key='leaf "ref"',
        metadata_key="lookup; key",
    )
    assert accepted.select("image_id, crop").fetchall() == [("a.png", "Rice"), ("b.png", "Rice")]
    assert rejected.select("source_row, reason").fetchall() == [
        (3, "missing metadata match"),
        (4, "missing metadata match"),
        (5, "ambiguous metadata match"),
    ]


def test_join_without_metadata_projections_still_checks_cardinality(connection):
    qa = connection.sql("SELECT 'Crop?' AS q, 'Rice' AS a, '01' AS ref")
    labels = connection.sql("SELECT '02' AS code")
    accepted, rejected = SilverTransformer().transform(
        qa, {"question_text": "q", "answer": "a"}, labels, {}, qa_key="ref", metadata_key="code"
    )
    assert accepted.fetchall() == []
    assert rejected.select("reason").fetchall() == [("missing metadata match",)]


def test_join_keys_do_not_silently_replace_conflicting_image_ids(connection):
    qa = connection.sql("SELECT 'Crop?' AS q, 'Rice' AS a, '01' AS ref, 'first' AS image")
    labels = connection.sql("SELECT '01' AS code, 'second' AS photo")
    accepted, rejected = SilverTransformer().transform(
        qa,
        {"question_text": "q", "answer": "a", "image_id": "image"},
        labels,
        {"image_id": "photo"},
        qa_key="ref",
        metadata_key="code",
    )
    assert accepted.fetchall() == []
    assert rejected.select("image_id, reason").fetchall() == [("first", "conflicting image_id")]


def test_quarantines_unsupported_answer_type_from_qa_and_metadata(connection):
    qa = connection.sql(
        """
        SELECT * FROM (VALUES
            ('Q1', 'img1', 'Crop?', 'Rice', ' open '),
            ('Q2', 'img2', 'Healthy?', 'Yes', 'Closed'),
            ('Q3', 'img3', 'Blank?', 'Ok', '   '),
            ('Q4', 'img4', 'Null?', 'Ok', NULL),
            ('Q5', 'img5', 'Free?', 'Details', 'free_form'),
            ('Q6', 'img6', 'Meta bad?', 'Details', NULL),
            ('Q7', 'img7', 'Meta ok?', 'Yes', NULL),
            ('Q8', 'img8', 'Line break?', 'Yes', E'open\\n'),
            ('Q9', 'img9', 'Tab only?', 'Yes', E'\\t')
        ) AS t(qid, img, q, a, atype)
        """
    )
    metadata = connection.sql(
        """
        SELECT * FROM (VALUES
            ('img1', NULL),
            ('img2', NULL),
            ('img3', NULL),
            ('img4', NULL),
            ('img5', NULL),
            ('img6', 'free_form'),
            ('img7', ' OPEN '),
            ('img8', NULL),
            ('img9', NULL)
        ) AS m(img, atype)
        """
    )
    usable, quarantine = SilverTransformer().transform(
        qa,
        {"qa_id": "qid", "image_id": "img", "question_text": "q", "answer": "a", "answer_type": "atype"},
        metadata,
        {"image_id": "img", "answer_type": "atype"},
        qa_key="img",
        metadata_key="img",
    )

    usable_rows = rows_as_dicts(usable)
    assert [(row["qa_id"], row["answer_type"]) for row in usable_rows] == [
        ("Q1", "open"),
        ("Q2", "Closed"),
        ("Q3", None),
        ("Q4", None),
        ("Q7", "OPEN"),
        ("Q8", "open\n"),
        ("Q9", "\t"),
    ]
    quarantine_rows = rows_as_dicts(quarantine)
    assert [(row["qa_id"], row["answer_type"], row["reason"]) for row in quarantine_rows] == [
        ("Q5", "free_form", "unsupported answer_type"),
        ("Q6", "free_form", "unsupported answer_type"),
    ]
