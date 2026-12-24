"""Convert Zendesk HTML to reproducible Markdown, independently of storage."""

import hashlib
import re
import unicodedata
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote, urljoin, urlsplit

from bs4 import BeautifulSoup
from markdownify import MarkdownConverter

from src.models import ProcessedArticle, RawArticle

REMOVE = (
    "script, style, head, iframe, object, embed, applet, template, noscript, "
    "svg, canvas, nav, [role=navigation], .breadcrumbs, .article-navigation, "
    ".ad, .ads, .advertisement, .ad-banner, .adsbygoogle, #advertisement"
)


def _destination(base: str, value: str, *, image: bool = False) -> str:
    value = value.strip()
    if not value or re.search(r"[\x00-\x1f\\]", value):
        return ""
    try:
        target = urljoin(base, value)
        parts = urlsplit(target)
        if parts.scheme in ("https", "http"):
            if not parts.hostname or parts.username or " " in parts.netloc:
                return ""
        elif image or parts.scheme not in ("mailto", "tel"):
            return ""
    except ValueError:
        return ""
    return quote(target, safe=":/?#[]@!$&'*+,;=%")


class _Converter(MarkdownConverter):
    def convert_pre(self, el, text, parent_tags):
        # A longer fence keeps literal backticks inside the code block.
        for br in el.find_all("br"):
            br.replace_with("\n")
        code = el.get_text()
        fence = "`" * max([3] + [len(run) + 1 for run in re.findall(r"`+", code)])
        if not code.endswith("\n"):
            code += "\n"
        return f"\n\n{fence}\n{code}{fence}\n\n"

    def process_text(self, el, parent_tags=None):
        if parent_tags and ("code" in parent_tags or "pre" in parent_tags):
            return str(el)
        text = super().process_text(el, parent_tags)
        return re.sub(r"\s+", " ", text)


def _body(html: str, source: str) -> str:
    if not isinstance(html, str) or not html.strip():
        raise ValueError("Empty article HTML")
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.select(REMOVE):
        tag.decompose()
    for tag in soup.find_all("span"):
        tag.unwrap()
    soup.smooth()

    for tag in soup.find_all(["a", "img"]):
        image = tag.name == "img"
        attr = "src" if image else "href"
        target = _destination(source, tag.get(attr, ""), image=image)
        if target:
            tag[attr] = target
        elif image:
            tag.replace_with(tag.get("alt", ""))
        else:
            tag.unwrap()

    if not soup.get_text(strip=True) and not soup.find("img"):
        raise ValueError("No usable article content")
    if soup.find("h1"):
        for heading in soup.find_all(re.compile("^h[1-6]$")):
            heading.name = f"h{min(6, int(heading.name[1]) + 1)}"

    converter = _Converter(heading_style="ATX", bullets="-", table_infer_header=True,
                           keep_inline_images_in={tag.parent.name for tag in soup.find_all("img")})
    body = converter.convert_soup(soup).strip()
    if not body:
        raise ValueError("Empty Markdown body")
    return body


def _filename(article_id: str, title: str) -> str:
    if not re.fullmatch(r"[0-9]{1,32}", article_id):
        raise ValueError("Invalid Zendesk article ID")
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    slug = re.sub("[^a-z0-9]+", "-", ascii_title.lower()).strip("-")[:100].rstrip("-")
    return f"{article_id}-{slug or 'article'}.md"


def process_article(article: RawArticle) -> ProcessedArticle:
    title = " ".join(article.title.split())
    if not title or not _destination("", article.source_url, image=True):
        raise ValueError("Invalid article title or source URL")
    filename = _filename(article.article_id, title)
    body = _body(article.body, article.source_url)
    document = (
        f"# {title}\n\n"
        f"Article ID: {article.article_id}  \n"
        f"Article URL: <{article.source_url}>  \n"
        f"Locale: {article.locale}\n\n"
        f"{body}\n"
    )
    return ProcessedArticle(
        article_id=article.article_id,
        title=article.title,
        source_url=article.source_url,
        locale=article.locale,
        section_id=article.section_id,
        created_at=article.created_at,
        updated_at=article.updated_at,
        labels=list(article.labels),
        filename=filename,
        markdown_content=document,
        content_hash=hashlib.sha256(document.encode("utf-8")).hexdigest(),
    )


def write_article(article: ProcessedArticle, output_dir: Path) -> Path:
    """Atomically replace a single document within the caller's directory."""
    if article.filename != _filename(article.article_id, article.title):
        raise ValueError("Invalid article filename")
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / article.filename
    temporary = None
    try:
        with NamedTemporaryFile(dir=directory, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(article.markdown_content.encode("utf-8"))
        temporary.replace(target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return target
