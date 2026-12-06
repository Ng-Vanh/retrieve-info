"""Deterministic text extraction; site selectors are configurable, not assumed universal."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import importlib.util
import re

from lxml import etree, html


def class_xpath(name):
    return "//*[contains(concat(' ',normalize-space(@class),' '),' "+name+" ')]"


# Provisional layout hints. The research harness records which ones actually match raw HTML.
HANDLERS = {
    'hust.edu.vn': ["//*[@id='hometext' or @id='bodytext']", class_xpath('news-bodyhtml'), class_xpath('bodytext')],
    'clc.hust.edu.vn': [class_xpath('entry-content'), class_xpath('td-post-content'), class_xpath('post-content')],
    'fami.hust.edu.vn': [class_xpath('article-content'), class_xpath('entry-content'), class_xpath('post-content'), class_xpath('detail-content'), class_xpath('content-detail')],
}
REMOVE_CLASSES = re.compile(r'(^|[\s_-])(sidebar|navigation|breadcrumb|related|share|sharing|social|advertisement|cookie|pagination|comments?|menu|post-rating)([\s_-]|$)', re.I)
BLOCKS = {'p','div','section','article','main','blockquote','h1','h2','h3','h4','h5','h6','ul','ol','li','dl','dt','dd','figure','figcaption','pre','address'}


class ContentProblem(Exception):
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


@dataclass
class Extraction:
    text: str
    title: str
    method: str
    quality: dict


def decode_html(raw: bytes, content_type='') -> str:
    # UTF-8 first prevents a stale ISO-8859-1 HTTP header corrupting Vietnamese.
    try:
        return raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        match = re.search(r'charset\s*=\s*["\']?([\w.-]+)', content_type, re.I)
        meta = re.search(br'charset\s*=\s*["\']?([\w.-]+)', raw[:8192], re.I)
        for encoding in [match[1] if match else None, meta[1].decode('ascii') if meta else None, 'windows-1258']:
            if encoding:
                try:
                    return raw.decode(encoding)
                except (UnicodeDecodeError, LookupError):
                    continue
    raise ContentProblem('encoding', 'Unable to decode HTML without replacement characters')


def clean(node):
    node = deepcopy(node)
    for el in list(node.iterdescendants()):
        # Comments are nodes too; their get() can return None despite a default.
        # render() already skips non-element nodes while preserving their tails.
        if not isinstance(el.tag, str):
            continue
        tag = el.tag
        if tag in {'script','style','noscript','template','svg','canvas','nav','aside','footer','form','button','input','select'} or el.get('hidden') is not None or el.get('aria-hidden')=='true' or re.search(r'display\s*:\s*none|visibility\s*:\s*hidden',el.get('style',''),re.I) or REMOVE_CLASSES.search(el.get('class','')+' '+el.get('id','')):
            if el.getparent() is not None:
                el.drop_tree()
        elif tag=='header' and not any(a.tag=='article' for a in el.iterancestors()):
            el.drop_tree()
    return node


def render(node) -> str:
    """Traverse once, preserving block order, list membership and table cell boundaries."""
    output = []
    def walk(el):
        if not isinstance(el.tag,str):
            return
        tag = el.tag.lower()
        if tag=='table':
            output.append('\n')
            for row in el.xpath('.//tr'):
                cells = row.xpath('./th|./td')
                output.append(' | '.join(' '.join(c.itertext()).strip() for c in cells)+'\n')
            output.append('\n')
            return
        if tag=='br':
            output.append('\n')
            return
        if tag in BLOCKS:
            output.append('\n')
        if tag=='li':
            output.append('- ')
        if el.text:
            output.append(el.text)
        for child in el:
            walk(child)
            if child.tail:
                output.append(child.tail)
        if tag in BLOCKS:
            output.append('\n')
    walk(node)
    lines = [re.sub(r'[^\S\n]+',' ',s).strip() for s in ''.join(output).splitlines()]
    # Only collapse blank lines; repeated cells/paragraphs can be meaningful original content.
    return '\n'.join(s for s in lines if s).strip()


def page_problem(tree):
    labels=[' '.join(el.itertext()).strip().casefold() for el in tree.xpath('//title | //h1')]
    if tree.xpath("//*[contains(concat(' ',normalize-space(@class),' '),' error404 ') or @id='error404']"):
        return ContentProblem('not_found','Soft 404 page template')
    if tree.xpath("//*[contains(concat(' ',normalize-space(@class),' '),' floodblocker ')]") or any(re.match(r'^hãy đợi\b', t) for t in labels):
        # NukeViet anti-flood (hust.edu.vn): temporary, so the domain cools down instead of saving it.
        return ContentProblem('temporary','Anti-flood wait page (rate limited); cooling down')
    if tree.xpath("//*[@id='cf-challenge-running' or @id='challenge-form']") or any(re.search(r'^(just a moment[.!…]*|access denied|attention required|verify (you are|that you are) human|captcha)\s*(?:[|–-].*)?$', title) for title in labels):
        return ContentProblem('access_denied','Access-control/challenge page; no bypass attempted')
    if any(re.search(r'^(404\b|410\b|page not found\b|not found\b|không tìm thấy trang\b|trang không tồn tại\b)',title) for title in labels):
        return ContentProblem('not_found','Soft 404/410 error page')
    if any(re.search(r'^(503\b|502\b|service unavailable\b|temporarily unavailable\b|bảo trì\b|website đang bảo trì\b)',title) for title in labels):
        return ContentProblem('temporary','Temporary error/maintenance page')
    return None


def _render_roots(roots) -> str:
    # Avoid extracting a nested main/article twice.
    selected=set(roots)
    deduped=[el for el in roots if not any(parent in selected for parent in el.iterancestors())]
    return '\n'.join(render(clean(el)) for el in deduped).strip()


def extract(source: str, host: str, *, min_chars=80, method='auto', selectors=None) -> Extraction:
    if not source.strip():
        raise ContentProblem('empty','Empty HTML response')
    try:
        tree=html.fromstring(source)
    except (etree.ParserError,ValueError) as exc:
        raise ContentProblem('invalid_html',str(exc)) from exc
    problem=page_problem(tree)
    if problem:
        raise problem
    title_nodes=[]
    for xpath in ['//article//h1[1]','//main//h1[1]','//h1[not(ancestor::header)][1]']:
        title_nodes=tree.xpath(xpath)
        if title_nodes:break
    title=' '.join(title_nodes[0].itertext()).strip() if title_nodes else ''.join(tree.xpath('//title/text()')).strip()
    text='';chosen=''
    if method in {'trafilatura','readability'}:
        if method=='trafilatura':
            if not importlib.util.find_spec('trafilatura'):
                raise ContentProblem('dependency','Install trafilatura for this extraction method')
            import trafilatura
            text=trafilatura.extract(source,output_format='txt',include_comments=False,include_tables=True,favor_recall=True,deduplicate=False) or ''
        else:
            if not importlib.util.find_spec('readability'):
                raise ContentProblem('dependency','Install readability-lxml for this extraction method')
            from readability import Document
            text=render(clean(html.fromstring(Document(source).summary())))
        chosen=method
    else:
        candidates=[]
        if method in {'auto','domain'}:
            for selector in (HANDLERS.get(host,[]) if selectors is None else selectors):
                candidates.append(('domain:'+selector,tree.xpath(selector)))
            for selector in ['//article','//main',"//*[@role='main']"]:
                candidates.append(('semantic:'+selector,tree.xpath(selector)))
        best_text='';best_chosen=''
        for label,roots in candidates:
            if not roots:
                continue
            rendered=_render_roots(roots)
            if len(rendered)>len(best_text):
                best_text,best_chosen=rendered,label
            if len(rendered)>=min_chars:
                break
        if len(best_text)<min_chars and method=='auto' and importlib.util.find_spec('trafilatura'):
            # Generic templates without article/main (e.g. NukeViet sites): boilerplate removal by trafilatura.
            import trafilatura
            generic=trafilatura.extract(source,output_format='txt',include_comments=False,include_tables=True,favor_recall=True,deduplicate=False) or ''
            generic='\n'.join(s for s in (re.sub(r'\s+',' ',line).strip() for line in generic.splitlines()) if s)
            if len(generic)>len(best_text):
                best_text,best_chosen=generic,'trafilatura_fallback'
                # The first loose <h1> on such templates is often a block heading, not the page title.
                title=re.sub(r'\s+',' ',''.join(tree.xpath('//title/text()'))).strip() or title
        if not best_text:
            body=tree.xpath('//body') or [tree]
            body_text=_render_roots(body)
            if len(body_text)>len(best_text):
                best_text,best_chosen=body_text,'body_fallback'
        text,chosen=best_text,best_chosen or 'body_fallback'
    if title and title not in text.splitlines():
        text=title+'\n'+text
    content_length=len(text)-len(title)
    if content_length < min_chars or sum(c.isalpha() for c in text)<min_chars//3:
        shell=bool(tree.xpath('//script[@src] | //*[@id="root" or @id="app" or @id="__next"]'))
        raise ContentProblem('needs_rendering' if shell else 'low_quality',f'Insufficient main text: {content_length} characters')
    if '\ufffd' in text:
        raise ContentProblem('encoding','Replacement character in extracted content')
    links=sum(len(''.join(el.itertext())) for el in tree.xpath('//a'))
    quality={'characters':len(text),'lines':len(text.splitlines()),'selector_matched':chosen.startswith('domain:'),'body_fallback':chosen=='body_fallback','source_link_characters':links}
    if chosen=='body_fallback' and links>len(text)*0.85:
        raise ContentProblem('low_quality','No main container and mostly navigation links')
    return Extraction(text,title,chosen,quality)
