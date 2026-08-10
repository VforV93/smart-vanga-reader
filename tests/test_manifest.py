from svr.reader.manifest import detect_filler_pages


def test_front_matter_run_detected():
    # MHA chapter 1 shape: five ≤2-panel pages up front, then the story.
    counts = [1, 2, 2, 1, 2, 5, 2, 1, 1, 5, 3, 5, 4, 6, 5]
    assert detect_filler_pages(counts) == {1, 2, 3, 4, 5}


def test_front_matter_stops_at_first_dense_page():
    # A splash story page (1 panel) in the middle should NOT be flagged.
    counts = [1, 2, 5, 1, 5, 4]  # page 4 is a mid-chapter splash
    assert detect_filler_pages(counts) == {1, 2}


def test_last_page_flagged_when_low_panel():
    counts = [5, 6, 4, 5, 1]
    assert detect_filler_pages(counts) == {5}


def test_last_page_not_flagged_when_dense():
    counts = [5, 6, 4, 5]
    assert detect_filler_pages(counts) == set()


def test_chapter_with_no_front_or_back_matter():
    counts = [5, 6, 4, 5, 7, 6]
    assert detect_filler_pages(counts) == set()


def test_empty_chapter():
    assert detect_filler_pages([]) == set()


def test_all_low_panel_chapter():
    # Degenerate: every page is ≤2. Whole thing is filler.
    counts = [1, 2, 1, 2]
    assert detect_filler_pages(counts) == {1, 2, 3, 4}
