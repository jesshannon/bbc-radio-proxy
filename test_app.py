from app import clean, icy_block, icy_text, art_url


def test_icy_block_pads_to_16_byte_units():
    block = icy_block("StreamTitle='A - B';")
    assert block[0] * 16 == len(block) - 1
    assert block[1:].rstrip(b"\0") == b"StreamTitle='A - B';"


def test_icy_block_empty_text_is_zero_length():
    assert icy_block("") == b"\0"


def test_icy_text_with_and_without_image():
    assert icy_text("A - B") == "StreamTitle='A - B';"
    assert icy_text("A - B", "http://x/y.jpg") == "StreamTitle='A - B';StreamUrl='http://x/y.jpg';"


def test_clean_keeps_apostrophes_but_not_terminators():
    assert clean("Don't  Stop") == "Don't Stop"
    assert "';" not in clean("odd';title")


def test_art_url_fills_recipe():
    assert art_url("https://ichef.bbci.co.uk/images/ic/{recipe}/p0.jpg") == "https://ichef.bbci.co.uk/images/ic/640x640/p0.jpg"
    assert art_url(None) == ""
