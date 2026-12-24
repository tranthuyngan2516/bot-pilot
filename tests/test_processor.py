import hashlib
from dataclasses import replace

import pytest

from src.models import RawArticle
from src.processor import process_article, write_article

ARTICLE = RawArticle(
    "123", "Café Guide", "<p>Hello world</p>", "https://example.org/hc/articles/123",
    42, "en-us", "created", "updated", ["help"],
)


def render(html):
    return process_article(replace(ARTICLE, body=html)).markdown_content


def test_document():
    result = process_article(ARTICLE)
    assert result.markdown_content.startswith("# Café Guide\n")
    assert "Article ID: 123" in result.markdown_content
    assert ARTICLE.source_url in result.markdown_content
    assert "Locale: en-us" in result.markdown_content
    assert result.markdown_content.endswith("Hello world\n")
    assert result.labels == ["help"] and result.section_id == 42


def test_structure():
    text = render("<h1>Setup</h1><h2>Steps</h2><ol><li>Start</li><li>Stop</li></ol>"
                  "<ul><li>Check cable</li></ul><p><strong>Warning:</strong> <em>Note</em></p>")
    for part in ("## Setup", "### Steps", "1. Start\n2. Stop", "- Check cable",
                 "**Warning:**", "*Note*"):
        assert part in text


def test_table():
    text = render("<table><tr><th>Item</th></tr><tr><td>First</td></tr></table>")
    assert "| Item |\n| --- |\n| First |" in text


def test_code():
    code = "if x:\n    print('ok')\n\n\n    # ```"
    text = render(f"<code>a  b</code><pre><code>{code}</code></pre>")
    assert "`a  b`" in text
    assert f"````\n{code}\n````" in text


def test_links_and_entities():
    text = render('<a href="../faq?q=a&amp;b=c#top">A &amp; B</a> <a href="#step">Step</a>')
    assert "[A & B](https://example.org/hc/faq?q=a&b=c#top)" in text
    assert f"[Step]({ARTICLE.source_url}#step)" in text


def test_image():
    text = render('<figure><img src="/a b.png" alt="Example"><figcaption>Screen</figcaption></figure>')
    assert "![Example](https://example.org/a%20b.png)" in text
    assert "Screen" in text


@pytest.mark.parametrize("scheme", ["javaScript", "data", "vbscript", "java&#10;script"])
def test_unsafe_links(scheme):
    text = render(f'<a href="{scheme}:bad">Read</a><img src="{scheme}:bad" alt="Diagram">')
    assert "bad" not in text
    assert "Read" in text and "Diagram" in text


def test_irrelevant_content():
    text = render('<script>bad</script><style>bad</style><iframe>bad</iframe>'
                  '<nav>bad</nav><div class="advertisement">bad</div><aside>Note</aside>')
    assert "bad" not in text and "Note" in text


@pytest.mark.parametrize("html", ["", "   ", "<p>&nbsp;</p>", "<script>bad", "<div><br>"])
def test_no_content(html):
    with pytest.raises(ValueError):
        render(html)


def test_recover_unclosed_markup():
    assert "**Useful**" in render("<p><b>Useful")


def test_filename():
    assert process_article(ARTICLE).filename == "123-cafe-guide.md"
    name = process_article(replace(ARTICLE, title="../../" + "x" * 500)).filename
    assert name == "123-" + "x" * 100 + ".md"
    assert process_article(replace(ARTICLE, title="日本語")).filename == "123-article.md"
    with pytest.raises(ValueError):
        process_article(replace(ARTICLE, article_id="../abc"))


def test_hash():
    result = process_article(ARTICLE)
    assert result == process_article(ARTICLE)
    assert result.content_hash == hashlib.sha256(result.markdown_content.encode()).hexdigest()
    styled = '<p style="color:red">Hello  <span class="x">world</span></p>'
    assert process_article(replace(ARTICLE, body=styled)).content_hash == result.content_hash
    newer = process_article(replace(ARTICLE, created_at="then", updated_at="now"))
    assert newer.updated_at == "now" and newer.content_hash == result.content_hash


@pytest.mark.parametrize("change", [
    {"body": "Different"}, {"title": "Other"}, {"source_url": "https://example.org/new"},
    {"locale": "fr"},
])
def test_meaningful_change(change):
    assert process_article(replace(ARTICLE, **change)).content_hash != process_article(ARTICLE).content_hash


def test_write(tmp_path):
    result = process_article(ARTICLE)
    directory = tmp_path / "articles"
    path = write_article(result, directory)
    assert path.read_bytes() == result.markdown_content.encode("utf-8")
    changed = process_article(replace(ARTICLE, body="New"))
    assert write_article(changed, directory) == path
    assert path.read_bytes() == changed.markdown_content.encode()
    assert list(directory.iterdir()) == [path]
    with pytest.raises(ValueError):
        write_article(replace(result, filename="../escape.md"), directory)


def test_code_breaks_keep_blank_lines_and_indentation():
    text = render("<pre><code>first<br>  second<br/><br>last</code></pre>")
    assert "```\nfirst\n  second\n\nlast\n```" in text
