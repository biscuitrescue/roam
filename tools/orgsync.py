#!/usr/bin/env python3
"""Two-way sync between org-roam notes (this repo) and an Obsidian vault (its own git repo).

  orgsync.py            pull vault, merge its edits into org, regenerate Markdown, push vault
  orgsync.py --init     take the current org notes as the starting point

Settings (environment): ORGSYNC_ORG, ORGSYNC_VAULT.
State from the last sync lives in <org repo>/.git/orgsync/{org,md}."""
import collections, datetime, difflib, fcntl, glob, os, re, shutil, subprocess, sys, tempfile, uuid
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
sys.dont_write_bytecode = True
import org2md as O, md2org as M

ORG = os.path.realpath(os.environ.get('ORGSYNC_ORG') or os.path.join(os.path.dirname(os.path.realpath(__file__)), '..'))
VAULT = os.path.realpath(os.environ.get('ORGSYNC_VAULT') or os.path.expanduser('~/vault'))
STATE = ORG + '/.git/orgsync'
MAX_DELETE = 5
ENV = {k: v for k, v in os.environ.items() if not k.startswith('GIT_') or k.startswith('GIT_SSH')}
ENV.update(ORGSYNC_RUNNING='1', GIT_TERMINAL_PROMPT='0')
problems = []


def say(*a): print('orgsync:', *a)


def git(repo, *a, ok=False):
    r = subprocess.run(['git', '-C', repo, *a], env=ENV, capture_output=True, text=True)
    if r.returncode and not ok:
        raise SystemExit(f'orgsync: git {" ".join(a)} failed in {repo}:\n{r.stderr or r.stdout}')
    return r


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
        if old and os.path.basename(old)[:-3] != d.name:      # drop alias generated for the old title
            extra = [x for x in extra]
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


def fresh_id(fm):
    return fmget(fm, 'id') or str(uuid.uuid4())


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
    writes, deletes, skip = {}, [], set()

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
                say('new note from vault:', name)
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
                r = subprocess.run(['git', 'merge-file', '-p', f'{t}/cur', f'{t}/base', f'{t}/vault'], capture_output=True, text=True, env=ENV)
            if r.returncode:
                problems.append(f'CONFLICT {name}: same lines changed in org and vault. Both kept as they are; make them agree on one side, then sync again')
                skip.add(i); continue
            text = r.stdout
        writes[current[i]] = text
        say('org updated from vault:', name)
    for i, d in base.items():
        if i in seen:
            if i not in current and i not in skip:
                os.remove(seen[i][0]); say('removed from vault:', d.name)
            continue
        if i in current:
            if read(current[i]) == '\n'.join(d.lines):
                deletes.append(current[i])
            else:
                problems.append(f'{d.name}: deleted in vault but edited in org; org kept, note restored')
    if len(deletes) > MAX_DELETE:
        raise SystemExit(f'orgsync: vault is missing {len(deletes)} notes; refusing to delete that many from org. Nothing changed.')
    return writes, deletes, skip


def vault_commit(msg):
    git(VAULT, 'add', '-A')
    if git(VAULT, 'diff', '--cached', '--quiet', ok=True).returncode:
        git(VAULT, 'commit', '-qm', msg)


def main():
    if os.environ.get('ORGSYNC_RUNNING'):
        return
    lock = open(ORG + '/.git/orgsync.lock', 'w')
    fcntl.flock(lock, fcntl.LOCK_EX)
    if '--init' in sys.argv:
        forward(set()); say('initialised'); return
    if not os.path.isdir(STATE):
        raise SystemExit('orgsync: run with --init first')
    for x in ('rebase-merge', 'rebase-apply', 'MERGE_HEAD', 'CHERRY_PICK_HEAD'):
        if os.path.exists(f'{ORG}/.git/{x}'):
            say('git operation in progress; skipped'); return
    if git(ORG, 'status', '--porcelain', '--', '*.org', 'imgs').stdout.strip():
        say('uncommitted org changes; will sync after you commit them'); return
    if any(os.path.islink(p) for p in glob.glob(ORG + '/.#*.org')):
        say('unsaved org buffer in Emacs; skipped'); return
    remote = git(VAULT, 'remote').stdout.strip()
    vault_commit('vault: local edits')
    online = True
    if remote:
        if git(VAULT, 'fetch', '-q', ok=True).returncode:
            online = False; say('vault remote unreachable; syncing locally only')
        elif git(VAULT, 'rev-parse', '-q', '--verify', '@{u}', ok=True).returncode == 0 and git(VAULT, 'rebase', '-q', '@{u}', ok=True).returncode:
            git(VAULT, 'rebase', '--abort', ok=True)
            raise SystemExit(f'orgsync: vault edits here and on the remote conflict; resolve with: git -C {VAULT} pull --rebase')
    writes, deletes, skip = reverse()
    for rel, src in pending_images.items():
        dst = os.path.join(ORG, rel)
        if not os.path.exists(dst):
            os.makedirs(os.path.dirname(dst), exist_ok=True); shutil.copy(src, dst)
    for p, s in writes.items():
        write(p, s)
    for p in deletes:
        os.remove(p); say('deleted from org (still in git history):', os.path.basename(p))
    if writes or deletes:
        git(ORG, 'add', '-A', '--', *writes, *deletes, *[r for r in pending_images])
        if git(ORG, 'diff', '--cached', '--quiet', ok=True).returncode:
            git(ORG, 'commit', '-qm', 'sync: edits from obsidian vault')
    forward(skip)
    vault_commit('sync: from org')
    if remote and online:
        r = git(VAULT, 'push', '-q', '-u', remote.split()[0], 'HEAD', ok=True)
        if r.returncode:
            say('vault push failed; retried on next sync:', r.stderr.strip())
    for x in problems:
        say('!!', x)
    if problems:
        sys.exit(1)


if __name__ == '__main__':
    main()
