#!/usr/bin/env python3
"""Engine behind tools/org2md and tools/md2org.

org2md  converts notes whose org file changed since the last run.
md2org  converts notes whose Markdown changed since the last run.
Both compare with the copy saved by the last run in <org repo>/.git/orgsync/{org,md}.
A note changed on both sides is merged; if the same lines changed, it is left alone
unless --force is given, which lets the side being converted win. No git commits are made.

Settings (environment): ORGSYNC_ORG, ORGSYNC_VAULT."""
import argparse, collections, datetime, difflib, fcntl, glob, os, re, shutil, subprocess, sys, tempfile, uuid
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
sys.dont_write_bytecode = True
import to_md as O, to_org as M

ORG = os.path.realpath(os.environ.get('ORGSYNC_ORG') or os.path.join(os.path.dirname(os.path.realpath(__file__)), '..', '..'))
VAULT = os.path.realpath(os.environ.get('ORGSYNC_VAULT') or os.path.expanduser('~/vault'))
STATE = ORG + '/.git/orgsync'
TRASH = ORG + '/.git/orgsync-trash'
MODE, FORCE, DRY = None, False, False
MAX_DELETE = 5
problems = []


def say(*a): print(*a)


def trash(p):
    """Move a deleted note aside instead of erasing it."""
    os.makedirs(TRASH, exist_ok=True)
    shutil.move(p, f'{TRASH}/{datetime.datetime.now():%Y%m%d%H%M%S}-{os.path.basename(p)}')


def read(p):
    with open(p, encoding='utf-8') as f:
        return f.read().replace('\r\n', '\n')


def write(p, s):
    if os.path.exists(p) and read(p) == s:
        return
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + '.tmp~', 'w', encoding='utf-8', newline='\n') as f:
        f.write(s)
    os.replace(p + '.tmp~', p)


def split(text):
    """Front matter lines and body lines of a Markdown file."""
    m = re.match(r'---\n(.*?)\n?---[ \t]*(?:\n|$)', text, re.S)
    fm = m[1].split('\n') if m and m[1] else []
    return fm, text[m.end() if m else 0:].strip('\n').split('\n')


def fmget(fm, key):
    return next((l.split(':', 1)[1].strip().strip('"\'') for l in fm if l.startswith(key + ':')), None)


def extras(fm):
    """Front matter that did not come from org (tags etc.), kept as is."""
    out, keep = [], True
    for l in fm:
        if l and not l[0].isspace() and not l.startswith('-'):
            keep = l.split(':')[0] not in ('id', 'created')
        if keep and l.strip():
            out.append(l)
    return out


def notes(root):
    out = []
    for dp, dn, fn in os.walk(root):
        dn[:] = sorted(d for d in dn if not d.startswith('.'))
        out += [os.path.join(dp, f) for f in sorted(fn) if f.endswith('.md')]
    return out


def words(s):
    return collections.Counter(re.findall(r'[^\W_]+', s))


def image(target):
    """Copy a vault image into org's imgs/ and return its org path."""
    target = target.split('#')[0]
    hit = os.path.join(VAULT, target)
    if not os.path.isfile(hit):
        base = os.path.basename(target)
        hit = next((os.path.join(dp, base) for dp, dn, fn in os.walk(VAULT) if base in fn and '/.' not in dp[len(VAULT):]), None)
    if not hit:
        return target
    rel = 'imgs/' + os.path.basename(hit)
    if os.path.relpath(hit, VAULT).startswith('imgs/'):
        rel = os.path.relpath(hit, VAULT)
    pending_images[rel] = hit
    return rel


pending_images = {}


def save_state():
    tmp = STATE + '.new'
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp + '/org'); os.makedirs(tmp + '/md')
    return tmp


def forward(skip):
    """Write Markdown for every org note except ids in skip; refresh saved state."""
    O.use(ORG)
    where = {}
    for p in notes(VAULT):
        i = fmget(split(read(p))[0], 'id')
        if i and (i not in where or os.path.basename(p)[:-3] == getattr(O.ids.get(i, (None,))[0], 'name', None)):
            where[i] = p
    tmp = save_state()
    for i in skip:                       # untouched on both sides: keep the old base
        for kind in ('org', 'md'):
            for f in glob.glob(f'{STATE}/{kind}/*'):
                if (kind == 'md' and os.path.basename(f) == i + '.md') or (kind == 'org' and re.search(r'^:ID:\s+' + re.escape(i) + r'\s*$', read(f), re.M)):
                    shutil.copy(f, f'{tmp}/{kind}/')
    for d in O.docs.values():
        if d.id in skip:
            continue
        old = where.get(d.id)
        extra = extras(split(read(old))[0]) if old else []
        text = '\n'.join(O.front(d, extra)) + '\n' + '\n'.join(O.body(d)[0]) + '\n'
        new = os.path.join(os.path.dirname(old) if old else VAULT, d.name + '.md')
        if old and old != new:
            os.remove(old)
        write(new, text)
        write(f'{tmp}/md/{d.id}.md', text)
        shutil.copy(d.path, tmp + '/org/')
    for p in glob.glob(ORG + '/imgs/**', recursive=True):
        if os.path.isfile(p):
            q = os.path.join(VAULT, os.path.relpath(p, ORG))
            if not os.path.exists(q) or open(p, 'rb').read() != open(q, 'rb').read():
                os.makedirs(os.path.dirname(q), exist_ok=True); shutil.copy(p, q)
    shutil.rmtree(STATE + '.old', ignore_errors=True)
    if os.path.exists(STATE):
        os.rename(STATE, STATE + '.old')
    os.rename(tmp, STATE)
    shutil.rmtree(STATE + '.old', ignore_errors=True)


def reverse():
    """Work out org changes for vault edits. Returns (writes, deletes, skip ids)."""
    base_md = {os.path.basename(p)[:-3]: read(p) for p in glob.glob(STATE + '/md/*.md')}
    O.use(STATE + '/org')
    base = {d.id: d for d in O.docs.values()}
    current = {}
    for p in glob.glob(ORG + '/*.org'):
        if not os.path.islink(p) and (m := re.search(r'^:ID:\s+(\S+)', read(p), re.M)):
            current[m[1]] = p
    seen, new = {}, []
    files = [(p, *split(read(p))) for p in notes(VAULT)]
    files.sort(key=lambda x: os.path.basename(x[0])[:-3] != getattr(base.get(fmget(x[1], 'id')), 'name', None))
    for p, fm, b in files:
        i = fmget(fm, 'id')
        if i in base and i not in seen:
            seen[i] = (p, fm, b)
        elif any(l.strip() for l in b):
            nid = str(uuid.uuid4()) if not i or i in seen or i in current else i
            seen[nid] = (p, fm, b); new.append(nid)
    names = {os.path.basename(v[0])[:-3].lower(): k for k, v in seen.items()}
    for i, d in base.items():
        names.setdefault(d.name.lower(), i)
    writes, deletes, gone, skip = {}, [], [], set()
    org_changed = {i for i in base.keys() | current.keys()
                   if i not in base or i not in current or read(current[i]) != '\n'.join(base[i].lines)}
    md_changed = set(new) | {i for i, d in base.items() if i not in seen or os.path.basename(seen[i][0])[:-3] != d.name
                             or seen[i][2] != split(base_md[i])[1]}
    label = lambda i: os.path.basename(seen[i][0])[:-3] if i in seen else base[i].name if i in base else os.path.basename(current[i])
    mine, other = (org_changed, md_changed) if MODE == 'org2md' else (md_changed, org_changed)
    for i in sorted(mine, key=label):
        say('convert:', label(i), '(changed on both sides)' if i in other else '')
    for i in sorted(other - mine, key=label):
        say('skip:   ', label(i), '- changed only on the other side, run', 'md2org' if MODE == 'org2md' else 'org2md')
    if not mine:
        say('nothing to convert')
    if DRY or not mine:
        return None
    skip |= other - mine

    def check(label, md, org, fn):
        """Refuse a translation that loses text."""
        t = tempfile.mkdtemp()
        try:
            with open(f'{t}/{fn}', 'w', encoding='utf-8') as f:
                f.write('\n'.join(org))
            keep = dict(O.docs), dict(O.ids)
            O.load(f'{t}/{fn}')
            back = O.body(O.docs[fn])[0]
            O.docs.clear(); O.docs.update(keep[0]); O.ids.clear(); O.ids.update(keep[1])
        finally:
            shutil.rmtree(t)
        text = re.sub(r'\[\[[^\[\]|]*(\\?\|)?', ' ', '\n'.join(md))   # link targets change on renames
        lost = words(text) - words('\n'.join(back)) - words('\n'.join(org))
        if lost:
            problems.append(f'{label}: could not translate safely (would lose {sorted(lost)[:5]}); left alone on both sides')
        return not lost

    for i, (p, fm, b) in seen.items():
        if i in skip:
            continue
        name = os.path.basename(p)[:-3]
        if i in new:
            now = datetime.datetime.fromtimestamp(os.path.getmtime(p))
            fn = f'{now:%Y%m%d%H%M%S}-{re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "note"}.org'
            d = O.Doc(); d.id, d.fn, d.heads, d.name = i, fn, [], name
            head = [':PROPERTIES:', f':ID:       {i}', ':END:', f'#+title: {name}', '']
            d.lines = head
            org = head + M.convert(M.Ctx(d, names, image), b) + ['']
            if check(name, b, org, fn):
                writes[os.path.join(ORG, fn)] = '\n'.join(org)
                pass
            else:
                skip.add(i)
            if fmget(fm, 'id') != i:     # so the regenerated file replaces this one
                rest = [l for l in fm if not l.startswith('id:')]
                write(p, '\n'.join(['---', f'id: {i}', *rest, '---', '']) + '\n' + '\n'.join(b) + '\n')
            continue
        d = base[i]
        old = split(base_md[i])[1]
        renamed = name != d.name
        if b == old and not renamed:
            continue
        if i not in current:
            problems.append(f'{name}: deleted in org but edited in the vault; left alone. Delete the vault note to confirm'); skip.add(i)
            continue
        org = M.patch(d, b, names, image) if b != old else list(d.lines)
        if renamed:
            k = next((k for k, l in enumerate(org) if l.lower().startswith('#+title:')), None)
            if k is not None:
                org[k] = '#+title: ' + name
        if not check(name, b, org, d.fn):
            skip.add(i); continue
        cur = read(current[i])
        text = '\n'.join(org)
        if cur != '\n'.join(d.lines):
            with tempfile.TemporaryDirectory() as t:
                for f, s in (('cur', cur), ('base', '\n'.join(d.lines)), ('vault', text)):
                    open(f'{t}/{f}', 'w', encoding='utf-8').write(s)
                r = subprocess.run(['git', 'merge-file', '-p', *([] if not FORCE else ['--ours' if MODE == 'org2md' else '--theirs']), f'{t}/cur', f'{t}/base', f'{t}/vault'], capture_output=True, text=True)
            if r.returncode:
                newer = 'org' if os.path.getmtime(current[i]) > os.path.getmtime(p) else 'md'
                problems.append(f'CONFLICT {name}: same lines changed in org and md ({newer} saved last). Left alone; edit one side to match, or rerun with --force to let {"org" if MODE == "org2md" else "md"} win')
                skip.add(i); continue
            text = r.stdout
        writes[current[i]] = text
    for i, d in base.items():
        if i in skip:
            continue
        if i in seen:
            if i not in current:
                gone.append(seen[i][0])
            continue
        if i in current:
            if read(current[i]) == '\n'.join(d.lines):
                deletes.append(current[i])
            else:
                problems.append(f'{d.name}: deleted in vault but edited in org; org kept, note restored')
    if len(deletes) + len(gone) > MAX_DELETE and not FORCE:
        raise SystemExit(f'{len(deletes) + len(gone)} notes would be deleted. Nothing changed; use --force if that is right.')
    return writes, deletes + gone, skip


def main(mode):
    global MODE, FORCE, DRY
    ap = argparse.ArgumentParser(prog=mode, description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('-n', '--dry-run', action='store_true', help='only list what would be converted')
    ap.add_argument('--force', action='store_true', help='on conflicts, let the side being converted win')
    ap.add_argument('--init', action='store_true', help='rewrite all Markdown from org and start afresh')
    a = ap.parse_args()
    MODE, FORCE, DRY = mode, a.force, a.dry_run
    lock = open(ORG + '/.git/orgsync.lock', 'w')
    fcntl.flock(lock, fcntl.LOCK_EX)
    if a.init:
        forward(set()); return
    if not os.path.isdir(STATE):
        raise SystemExit('no saved state; run org2md --init first (it overwrites the vault notes)')
    if not DRY and any(os.path.islink(p) for p in glob.glob(ORG + '/.#*.org')):
        raise SystemExit('unsaved org buffer in Emacs; save it first')
    plan = reverse()
    if plan is None:
        return
    writes, deletes, skip = plan
    for rel, src in pending_images.items():
        dst = os.path.join(ORG, rel)
        if not os.path.exists(dst):
            os.makedirs(os.path.dirname(dst), exist_ok=True); shutil.copy(src, dst)
    for p, s in writes.items():
        write(p, s)
    for p in deletes:
        trash(p); say('deleted:', p, f'(copy in {TRASH})')
    forward(skip)
    for x in problems:
        say('!!', x)
    if problems:
        sys.exit(1)
