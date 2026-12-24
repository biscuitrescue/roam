"""Patch edits made to generated Markdown back into the org source.

Only changed Markdown lines are translated; every other org line stays as it is."""
import re, difflib
import org2md as O

FENCE = re.compile(r'^(\s*)(`{3,}|~{3,})\s*([^`\s]*).*$')
ITEM = re.compile(r'^(\s*)([-+*]|\d+[.)])(?:\s+(.*)|)$')
IMG = re.compile(r'\.(png|jpe?g|gif|svg|webp|bmp|pdf)$', re.I)


class Ctx:
    """doc: current org Doc. names: note name (lower case) -> id. image: vault path -> org path."""
    def __init__(self, doc, names, image):
        self.doc, self.names, self.image = doc, names, image
        self.tok, self.langs, self.stars, self.ind = {}, {}, [], {}

    def learn(self, lines, start):
        """Remember how the replaced org lines spelled things, to keep the same spelling."""
        for k, l in enumerate(lines):
            if m := O.BEG.match(l):
                lang = m[3].split()[0].lower() if m[3] else ''
                self.langs.setdefault(O.LANG.get(lang, lang), l.strip())
            if m := O.HEAD.match(l):
                self.stars.append(len(m[1]))
            for m in O.LINK.finditer(l):
                self.tok[O.link(self.doc, m[1], m[2], start + k)] = m[0]
            for c in '=~':
                for m in O.EM[c].finditer(l):
                    self.tok.setdefault(O.code(m[1]), m[0])


def wiki(cx, inner, embed):
    target, _, alias = inner.replace('\\|', '|').partition('|')
    if IMG.search(target):
        return f'[[file:{cx.image(target)}]]'
    name, _, head = target.partition('#')
    key = name.strip().split('/')[-1].lower()
    nid = cx.names.get(key) if name else cx.doc.id
    if not nid:
        return f'[[{target}][{alias}]]' if alias else f'[[{target}]]'
    if not head:
        return f'[[id:{nid}][{alias or name}]]'
    path = [O.norm(O.linkhead(x)) for x in head.split('#')]
    d = cx.doc if nid == cx.doc.id else O.ids[nid][0] if nid in O.ids else None
    title = head.split('#')[-1]
    for h in d.heads if d else ():
        have = [O.norm(O.linkhead(O.md(d, y))) for y in h['path']]
        if have[-1] == path[-1] and (len(path) == 1 or have == path):
            title = re.sub(r'^(TODO|DONE)\s+', '', O.orgplain(h['raw']))
            if d is cx.doc and O.find(d, title) is not h:   # duplicate heading
                return f'[[#{h["slug"]}][{alias or title}]]'
            break
    title = title.replace('[', '').replace(']', '')
    pre = '' if nid == cx.doc.id else f'file:{d.fn}::' if d else None
    if pre is None:
        return f'[[id:{nid}][{alias or target}]]'
    return f'[[{pre}*{title}][{alias or title}]]'


RULES = [(re.compile(p), k) for p, k in [
    (r'(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)', 'code'),
    (r'(!?)\[\[([^\[\]]+)\]\]', 'wiki'),
    (r'!?\[((?:\\.|[^\[\]\\])*)\]\(<?([^()\s<>]*(?:\([^()\s]*\)[^()\s]*)*)>?(?:\s+"[^"]*")?\)', 'link'),
    (r'<(https?://[^>\s]+)>', 'auto'),
    (r'https?://[^\s<>\]"\']*[^\s<>\]"\'.,;:)]', 'raw'),
    (r'\\([!-/:-@\[-`{-~])', 'esc'),
    (r'\*\*(?=\S)(.+?)(?<=\S)\*\*(?!\*)', '*'),
    (r'~~(?=\S)(.+?)(?<=\S)~~', '+'),
    (r'==(?=\S)(.+?)(?<=\S)==', '*'),
    (r'<u>(.+?)</u>', '_'),
    (r'\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?!\*)', '/'),
    (r'(?<!\w)_(?=[^\s_])(.+?)(?<=[^\s_])_(?!\w)', '/'),
]]


def inline(cx, s):
    out, i = [], 0
    while i < len(s):
        for rx, k in RULES:
            m = rx.match(s, i)
            if m:
                break
        else:
            out.append(s[i]); i += 1
            continue
        t = m[0]
        if t in cx.tok:
            out.append(cx.tok[t])
        elif k == 'code':
            c = m[2]
            if len(c) > 2 and c[0] == c[-1] == ' ' and '`' in c:
                c = c[1:-1]
            q = '~' if (' ' in c or '=' in c) and '~' not in c else '='
            out.append(q + c + q)
        elif k == 'wiki':
            out.append(wiki(cx, m[2], m[1]))
        elif k == 'link':
            url = m[2].replace('%28', '(').replace('%29', ')')
            if IMG.search(url) and not url.startswith('http'):
                out.append(f'[[file:{cx.image(url.replace("%20", " "))}]]')
            elif m[1]:
                out.append(f'[[{url}][{inline(cx, m[1])}]]')
            else:
                out.append(f'[[{url}]]')
        elif k == 'auto':
            out.append(f'[[{m[1]}]]')
        elif k == 'raw':
            out.append(t)
        elif k == 'esc':
            out.append(m[1])
        else:
            out.append(k + inline(cx, m[1]) + k)
        i = m.end()
    return ''.join(out)


def convert(cx, lines):
    """Translate a run of Markdown lines to org lines."""
    out, i = [], 0

    def indent(n):
        if n in cx.ind:
            return cx.ind[n]
        k = max((x for x in cx.ind if x < n), default=0)
        return cx.ind.get(k, 0) + n - k

    while i < len(lines):
        l = lines[i].expandtabs(4)
        ind = len(l) - len(l.lstrip())
        t = l.strip()
        if not t:
            out.append(''); i += 1
            continue
        if m := FENCE.match(l):
            j = i + 1
            while j < len(lines) and not re.match(r'^\s*' + re.escape(m[2][0]) + '{%d,}\\s*$' % len(m[2]), lines[j]):
                j += 1
            pad = ' ' * indent(ind)
            out.append(pad + cx.langs.get(m[3].lower(), f'#+begin_src {m[3]}'.rstrip()))
            for x in lines[i + 1:j]:
                k = min(ind, len(x) - len(x.lstrip()))
                x = re.sub(r'^(\s*)(,*(?:\*+\s|#\+))', r'\1,\2', x[k:])
                out.append(pad + x if x.strip() else x)
            out.append(pad + '#+end_src')
            i = j + 1
            continue
        if m := re.match(r'^(#{1,6})\s+(.*?)(?:\s+#+)?$', l):
            n = len(m[1])
            if n == 6:
                n = next((x for x in cx.stars if x >= 6), 6)
            out.append('*' * n + ' ' + inline(cx, m[2]))
            cx.ind.clear(); i += 1
            continue
        if t.startswith('>'):
            j = i
            while j < len(lines) and lines[j].lstrip().startswith('>'):
                j += 1
            pad = ' ' * indent(ind)
            keep = cx.ind; cx.ind = {}
            inner = convert(cx, [re.sub(r'^\s*> ?', '', x) for x in lines[i:j]])
            cx.ind = keep
            out += [pad + '#+begin_quote'] + [(pad + x).rstrip() for x in inner] + [pad + '#+end_quote']
            i = j
            continue
        if t.startswith('|') and i + 1 < len(lines) and re.match(r'^\s*\|?[\s:|-]*-[\s:|-]*$', lines[i + 1]):
            j = i
            while j < len(lines) and lines[j].lstrip().startswith('|'):
                j += 1
            rows = []
            for k, x in enumerate(lines[i:j]):
                if k == 1:
                    continue
                x = re.sub(r'(?<!\\)\|\s*$', '', x.strip()[1:])
                rows.append([inline(cx, c.strip().replace('\\|', '|')).replace('|', '\\vert{}')
                             for c in re.split(r'(?<!\\)\|', x)])
            w = max(map(len, rows))
            rows = [r + [''] * (w - len(r)) for r in rows]
            W = [max(len(r[c]) for r in rows) for c in range(w)]
            pad = ' ' * indent(ind)
            fmt = [pad + '| ' + ' | '.join(c.ljust(z) for c, z in zip(r, W)) + ' |' for r in rows]
            if any(rows[0]):
                fmt.insert(1, pad + '|' + '+'.join('-' * (z + 2) for z in W) + '|')
            else:
                fmt = fmt[1:]
            out += fmt
            i = j
            continue
        if re.match(r'^(?:-{3,}|\*{3,}|_{3,})$', t):
            out.append('-----'); i += 1
            continue
        if m := re.match(r'^%%\s*(.*?)\s*%%$', t):
            out.append(' ' * indent(ind) + '# ' + inline(cx, m[1])); i += 1
            continue
        if m := ITEM.match(l):
            o = indent(ind)
            b = '-' if m[2] == '*' and o == 0 else m[2]
            cx.ind = {k: v for k, v in cx.ind.items() if k < ind}
            cx.ind[ind] = o
            cx.ind[ind + len(m[2]) + 1] = o + len(b) + 1
            out.append((' ' * o + b + ' ' + inline(cx, m[3] or '')).rstrip()); i += 1
            continue
        o = indent(ind)
        if ind == 0:
            cx.ind.clear(); o = 0
        out.append(' ' * o + inline(cx, t)); i += 1
    return out


def context(cx, md, upto):
    """List indentation in force just before md line upto: md column -> org column."""
    cx.ind = {}
    for md0, org in md:
        if md0 >= upto:
            break
        a, b = org
        if m := ITEM.match(a):
            k, n = len(m[1]), len(b) - len(b.lstrip())
            cx.ind = {x: y for x, y in cx.ind.items() if x < k}
            cx.ind[k] = n
            cx.ind[k + len(m[2]) + 1] = n + len(m[2]) + 1
        elif a and not a[0].isspace():
            cx.ind = {}


def patch(doc, new, names, image):
    """Return doc's org lines with the edits in Markdown lines `new` applied."""
    old, units = O.body(doc)
    solid = [u for u in units if u[3] > u[2]]
    first = {u[2]: u for u in solid}
    hunks = [list(h[1:]) for h in difflib.SequenceMatcher(None, old, new, False).get_opcodes() if h[0] != 'equal']
    merged = []
    for a0, a1, b0, b1 in hunks:
        for u in solid:
            if u[2] < a0 < u[3]:
                b0 -= a0 - u[2]; a0 = u[2]
            if u[2] < a1 < u[3]:
                b1 += u[3] - a1; a1 = u[3]
        if merged and a0 < merged[-1][1] or merged and b0 < merged[-1][3]:
            p = merged[-1]
            if a1 > p[1]:
                p[1], p[3] = a1, b1
            p[3] = max(p[3], b1)
        else:
            merged.append([a0, a1, b0, b1])
    lines = list(doc.lines)
    single = [(u[2], (old[u[2]], doc.lines[u[0]])) for u in solid if u[1] - u[0] == 1 and u[3] - u[2] == 1]
    for a0, a1, b0, b1 in reversed(merged):
        inside = [u for u in solid if u[2] >= a0 and u[3] <= a1]
        if inside:
            o0, o1 = inside[0][0], inside[-1][1]
        else:
            o0 = o1 = max([u[1] for u in units if u[3] <= a0], default=0)
        cx = Ctx(doc, names, image)
        cx.learn(doc.lines[o0:o1], o0)
        context(cx, single, a0)
        chunk = new[b0:b1]
        if inside and chunk and not chunk[0].strip() and doc.lines[o0].strip():
            chunk = chunk[1:]          # blank line the forward conversion had added
        org = convert(cx, chunk)
        gone, k = [], o0
        while k < o1:                  # keep property drawers of edited headings
            if re.match(r'\s*:PROPERTIES:\s*$', doc.lines[k]):
                e = k
                while not re.match(r'\s*:END:', doc.lines[e]):
                    e += 1
                gone += doc.lines[k:e + 1]; k = e
            k += 1
        if gone:
            h = next((n for n, x in enumerate(org) if O.HEAD.match(x)), None)
            if h is not None:
                org[h + 1:h + 1] = gone
        if o0 >= len(lines) and lines and lines[-1] == '':
            o0 = o1 = len(lines) - 1
        lines[o0:o1] = org
    return lines
