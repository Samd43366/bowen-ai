from app.services.chunking import chunk_document

SIZE, OVERLAP = 300, 60


def test_empty_text_gives_no_chunks():
    assert chunk_document("Doc", "   \n\n  ", SIZE, OVERLAP) == []


def test_every_chunk_carries_title_and_section_header():
    text = "# Doc\n\n## Fees\n\nThe reservation fee is ₦500,000.\n\n## Hours\n\nOpen 8:30 to 17:30."
    chunks = chunk_document("Doc", text, SIZE, OVERLAP)
    assert [c.heading for c in chunks] == ["Fees", "Hours"]
    assert chunks[0].content.startswith("Doc › Fees\n\n")
    assert "₦500,000" in chunks[0].body and "₦500,000" not in chunks[1].body


def test_new_section_starts_new_chunk_without_overlap():
    text = "## A\n\n" + "alpha sentence. " * 5 + "\n\n## B\n\nbeta only."
    chunks = chunk_document("T", text, SIZE, OVERLAP)
    assert chunks[-1].body == "beta only."


def test_long_section_is_split_with_overlap_and_bounded_size():
    sentences = [f"Sentence number {i} says something specific about item {i}." for i in range(40)]
    chunks = chunk_document("T", "## S\n\n" + " ".join(sentences), SIZE, OVERLAP)
    assert len(chunks) > 3
    assert all(len(c.body) <= SIZE + OVERLAP + 2 for c in chunks)
    # consecutive chunks of one section share text (the overlap)
    first_words = set(chunks[1].body.split()[:4])
    assert first_words & set(chunks[0].body.split()[-12:])


def test_all_input_text_is_covered():
    sentences = [f"Fact {i} is stated here." for i in range(60)]
    chunks = chunk_document("T", "## S\n\n" + " ".join(sentences), SIZE, OVERLAP)
    joined = " ".join(c.body for c in chunks)
    for s in sentences:
        assert s in joined


def test_unbroken_string_is_hard_split():
    chunks = chunk_document("T", "x" * 2000, SIZE, OVERLAP)
    assert len(chunks) >= 6
    assert all(len(c.body) <= SIZE + OVERLAP + 2 for c in chunks)


def test_markdown_table_stays_in_one_chunk():
    table = "| Plot | Price |\n| --- | --- |\n" + "\n".join(f"| {n} sqm | ₦{n}0,000 |" for n in (300, 450, 600))
    chunks = chunk_document("T", f"## Prices\n\n{table}", 500, OVERLAP)
    assert len(chunks) == 1 and "| 600 sqm |" in chunks[0].body


def test_indices_are_sequential():
    chunks = chunk_document("T", "## A\n\none\n\n## B\n\ntwo\n\n## C\n\nthree", SIZE, OVERLAP)
    assert [c.index for c in chunks] == [0, 1, 2]
