import pytest

from g2f.ini import dump, parse


def val(text):
    return parse(f"[s]\nK{text}\n")["s"]["K"]


def test_parse():
    d = parse('APP_NAME = x\n[security]\nSECRET_KEY = "a b"\n; c\n[actions]\nENABLED=true\n')
    assert d[""]["APP_NAME"] == "x" and d["security"]["SECRET_KEY"] == "a b" and d["actions"]["ENABLED"] == "true"


# go-ini v1.67.3 parser.go readValue:236-311, readKeyName:128, section:433, BOM:90
def test_inline_comment_cuts_value():
    assert val(" = abc#def") == "abc"
    assert val(" = abc ; note") == "abc"


def test_single_and_double_quotes_stripped_then_comment_dropped():
    assert val(" = 'abc'") == "abc"
    assert val(' = "abc" ; note') == "abc"
    assert val(' = "a"b"') == '"a"b"'          # quote inside: not "surrounded"
    assert val(' = "a b"') == "a b"


def test_backtick_and_triple_quote_keep_comment_symbols():
    assert val(" = `a#b;c` x") == "a#b;c"
    assert val(' = """abc"""') == "abc"
    assert val(' = """a`b"""') == "a`b"


def test_multiline_triple_quote():
    assert parse('[s]\nK = """a\nb"""\nL = 1\n')["s"] == {"K": "a\nb", "L": "1"}


def test_colon_delimiter():
    assert val(": abc") == "abc"


def test_section_header_comment():
    d = parse("[security] ; x\nSECRET_KEY = abc\n")
    assert d["security"]["SECRET_KEY"] == "abc"


def test_bom_and_duplicates():
    assert parse("﻿A = 1\n[s]\nB = 1\nB = 2\n")[""]["A"] == "1"
    assert parse("[s]\nB = 1\nB = 2\n")["s"]["B"] == "2"


def test_missing_delimiter_is_an_error():
    with pytest.raises(ValueError):
        parse("[s]\nnodelimiter\n")


# go-ini file.go:461-468 writer quoting
def test_dump_quoting_follows_go_ini():
    out = dump({"": {}, "s": {"a": "p#ss", "b": "x`y", "c": " pad ", "d": "plain"}})
    assert "a = `p#ss`" in out and 'b = """x`y"""' in out and 'c = " pad "' in out and "d = plain" in out


@pytest.mark.parametrize("v", ["a#b", "a;b", "a`b", "a\nb", " lead", "trail ", " both ", '"quoted"', "'q'", "", "a=b", "a:b",
                               "x\n", 'a"""b', "p#s`w"])
def test_roundtrip_awkward_values(v):
    d = {"": {"TOP": v}, "security": {"SECRET_KEY": v, "OTHER": "1"}}
    assert parse(dump(d)) == d


def test_roundtrip():
    d = parse("A = 1\n[s]\nB = 2\n")
    assert parse(dump(d)) == d


@pytest.mark.parametrize("text", [
    'SECRET_KEY = """hunter2-secret\n',
    '"hunter2-secret = 1\n',
    "hunter2-secret\n",
    "[hunter2-secret\n",
    '=hunter2-secret\n',
])
def test_parse_errors_name_the_line_not_its_content(text):
    with pytest.raises(ValueError) as e:
        parse("A = 1\n" + text)
    assert "line 2" in str(e.value) and "hunter2" not in str(e.value)
