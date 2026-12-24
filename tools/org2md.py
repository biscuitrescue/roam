"""org-roam to Obsidian Markdown conversion. Used by orgsync.py."""
import re,glob,os
warn=[]
LANG={'ps':'powershell','mssql':'sql','cmd':'batch','msf6':'msfconsole'}
HEAD=re.compile(r'^(\*+)\s+(.*?)\s*$'); TAGS=re.compile(r'\s+:[\w@:]+:\s*$')
BEG=re.compile(r'^(\s*)#\+begin_(\w+)\s*(.*?)\s*$',re.I); END=re.compile(r'^\s*#\+end_\w+.*$',re.I)
ITEM=re.compile(r'^(\s*)([-+]|\d+[.)]|(?<=\s)\*)(?:\s+(.*)|)$')
class Doc: pass
def blockend(L,i):
    head=None
    for j in range(i+1,len(L)):
        if END.match(L[j]): return j,j+1
        if BEG.match(L[j]): break
        if head is None and HEAD.match(L[j]): head=j
    return (head,head) if head else (len(L),len(L))
docs={}; ids={}
def norm(s): return re.sub(r'\W+',' ',re.sub(r'^(TODO|DONE)\s+','',s)).strip().lower()
def slug(s): return re.sub(r'[^\w\- ]','',s.lower()).replace(' ','-')
def orgplain(s):
    s=re.sub(r'\[\[[^\]]*\]\[([^\]]*)\]\]',r'\1',s)
    return s
def load(p):
    d=Doc(); d.path=p; d.fn=os.path.basename(p); d.lines=open(p,encoding='utf-8').read().split('\n')
    d.title=next((l.split(':',1)[1].strip() for l in d.lines if l.lower().startswith('#+title:')),d.fn[:-4])
    d.name=re.sub(r'[\\/:*?"<>|#^\[\]]','-',d.title); d.heads=[]; skip=0; cur=None; d.id=None
    for n,l in enumerate(d.lines):
        if n<skip: continue
        if BEG.match(l): skip=blockend(d.lines,n)[1]; continue
        m=HEAD.match(l)
        if m:
            cur={'n':n,'lvl':min(6,len(m[1])),'raw':TAGS.sub('',' '+m[2]).strip()}
            d.heads.append(cur)
        m=re.match(r'\s*:ID:\s+(\S+)',l)
        if m:
            ids[m[1]]=(d,cur)
            if cur is None: d.id=m[1]
    seen={}; st=[]
    for h in d.heads:
        s=slug(re.sub(r'^(TODO|DONE)\s+','',orgplain(h['raw']))); k=seen.get(s,0); seen[s]=k+1
        h['slug']=s if not k else f'{s}-{k}'
        while st and st[-1]['lvl']>=h['lvl']: st.pop()
        h['path']=st+[h]; st.append(h)
    docs[d.fn]=d
def use(src):
    """Load every org file in src as the current set of notes."""
    docs.clear(); ids.clear(); warn.clear()
    for p in sorted(glob.glob(src+'/*.org')):
        if not os.path.islink(p): load(p)
    names=[d.name.lower() for d in docs.values()]
    dup={n for n in names if names.count(n)>1}
    if dup: raise SystemExit(f'duplicate note titles: {dup}')
    noid=[d.fn for d in docs.values() if not d.id]
    if noid: raise SystemExit(f'org files without a file-level :ID:: {noid}')

def linkhead(s):
    return re.sub(r'\s+',' ',re.sub(r'[:#|^\\\[\]`*<>]|%%|~~',' ',s)).strip()
def md(d,h):
    if 'md' not in h: h['md']=inline(d,INT.sub(lambda m:m[2] or m[1].lstrip('*'),h['raw']),h['n'])
    return h['md']
INT=re.compile(r'\[\[(?!https?:)([^\[\]]+)\](?:\[([^\[\]]+)\])?\]')
def anchor(d,h):
    t=linkhead(md(d,h)); same=[x for x in d.heads if norm(linkhead(md(d,x)))==norm(t)]
    if len(same)==1: return '#'+t
    full=lambda x:[norm(linkhead(md(d,y))) for y in x['path']]
    if sum(full(x)==full(h) for x in same)>1: warn.append(f"{d.fn}:{h['n']+1}: duplicate heading path '{t}'; link hits first")
    return ''.join('#'+linkhead(md(d,x)) for x in h['path'])
def plain(s): return re.sub(r'(^|[\s(])([=~*/+])(\S|\S.*?\S)\2(?=$|[\s.,:;!?)])',r'\1\3',s).replace('|','-')
def wl(cur,d,h,desc):
    t=('' if d is cur else d.name)+(anchor(d,h) if h else '')
    desc=plain(desc) if desc else (h['raw'] if h else d.name)
    return f'[[{t}]]' if desc==t else f'[[{t}|{desc}]]'
def find(d,t):
    e=[h for h in d.heads if norm(orgplain(h['raw']))==norm(t)]
    return e[0] if e else None
def link(cur,t,desc,n):
    t=t.strip(); loc=f'{cur.fn}:{n+1}'
    if re.match(r'https?:',t):
        u=t.replace(' ','%20')
        if not desc: return f'<{u}>'
        u=u.replace('(','%28').replace(')','%29')
        return f'[{inline(cur,desc,n)}]({u})'
    if t.startswith('id:'):
        if t[3:] in ids: return wl(cur,*ids[t[3:]],desc)
        if desc: warn.append(f'{loc}: link to missing note {desc}'); return f'[[{plain(desc)}]]'
    elif t.startswith('#'):
        h=next((h for h in cur.heads if h['slug']==t[1:]),None) or (find(cur,desc) if desc else None)
        if h: return wl(cur,cur,h,desc)
    elif re.search(r'\.(png|jpe?g|gif|svg|webp|bmp|pdf)$',t,re.I):
        return '![['+re.sub(r'^(file:)?(\./)?','',t)+']]'
    elif t.startswith('*') or '.org::*' in t:
        d=cur; q=t[1:]
        if '.org::*' in t: f,q=t[5:].split('::*'); d=docs[os.path.basename(f)]
        h=find(d,q)
        if h: return wl(cur,d,h,desc)
        nt=next((x for x in docs.values() if norm(x.title)==norm(q)),None)
        if nt and nt is not cur and d is cur: warn.append(f'{loc}: {q} relinked to note'); return wl(cur,nt,None,desc)
        c=[(x,h) for x in docs.values() for h in x.heads if norm(orgplain(h['raw']))==norm(q)]
        warn.append(f"{loc}: heading '{q}' not in {d.fn}; candidates: {[(x.name,h['n']+1) for x,h in c]}")
        c=[y for y in c if y[0] is not cur] or c
        if len(c)>1:   # heading moved into a note that the old target links to
            text='\n'.join(d.lines); c=[y for y in c if y[0].id and 'id:'+y[0].id in text] or c
        if len(c)==1: return wl(cur,*c[0],desc)
        if desc and d is not cur: return wl(cur,d,None,desc)
        return f'[[#{linkhead(q)}|{plain(desc or q)}]]'
    elif re.fullmatch(r'[\w.-]+\.(com|net|org|io)',t): return f'[{desc or t}](https://{t})'
    warn.append(f'{loc}: UNRESOLVED [[{t}][{desc}]]')
    return f'[[{t}|{plain(desc)}]]' if desc and desc!=t else f'[[{t}]]'
def esc(s):
    s=re.sub(r'([\\`*$])',r'\\\1',s)
    s=re.sub(r'<(?=[A-Za-z/!?])',r'\\<',s)
    s=re.sub(r'(?<!\w)_|_(?!\w)',r'\\_',s)
    s=re.sub(r'(?<![\w&])#(?=[\w])',r'\\#',s)
    return s.replace('[[','\\[\\[').replace('==','\\=\\=').replace('~~','\\~\\~').replace('[^','\\[^')
def code(c):
    f='`'
    while f in c: f+='`'
    p=' ' if c[0]=='`' or c[-1]=='`' else ''
    return f+p+c+p+f
LINK=re.compile(r'\[\[([^\[\]]+)\](?:\[([^\[\]]+)\])?\]'); URL=re.compile(r'https?://[^\s<>\]"\']*[^\s<>\]"\'.,;:)]')
EM={c:re.compile(r'%s(\S|\S.*?\S)%s(?=$|[\s\-.,:!?;\'")}\[\\])'%(re.escape(c),re.escape(c))) for c in '=~*/+_'}
WR={'*':('**','**'),'/':('*','*'),'+':('~~','~~'),'_':('<u>','</u>')}
def inline(d,s,n):
    out=[];buf='';i=0
    def flush():
        nonlocal buf
        if buf: out.append(esc(buf)); buf=''
    while i<len(s):
        c=s[i]; r=None
        if c=='[' and (m:=LINK.match(s,i)): r=link(d,m[1],m[2],n)
        elif c=='h' and (i==0 or not s[i-1].isalnum()) and (m:=URL.match(s,i)): r=m[0]
        elif c in EM and (i==0 or s[i-1] in ' \t-–—(\'"{') and (m:=EM[c].match(s,i)):
            r=code(m[1]) if c in '=~' else WR[c][0]+inline(d,m[1],n)+WR[c][1]
        if r is not None: flush(); out.append(r); i=m.end()
        else: buf+=c; i+=1
    flush(); return ''.join(out)

def conv(d,lines,base,units=None):
    out=[];st=[];i=0;prev=None;mark=(0,0)
    def note():
        nonlocal mark
        if units is not None and (i,len(out))!=mark: units.append([mark[0],i,mark[1],len(out)])
        mark=(i,len(out))
    def blank():
        if out and out[-1].strip(): out.append('')
    def settle(ind):
        k=len(st)
        while st and st[-1][0]>=ind: st.pop()
        return st[-1][1] if st else 0, len(st)<k
    while i<len(lines):
        note(); l=lines[i].expandtabs(8); n=base+i
        if not l.strip(): out.append('');prev='blank'; i+=1; continue
        ind=len(l)-len(l.lstrip())
        if re.match(r'\s*:PROPERTIES:\s*$',l):
            while not re.match(r'\s*:END:',lines[i]): i+=1
            i+=1; continue
        if m:=HEAD.match(l):
            st.clear(); h=next(h for h in d.heads if h['n']==n)
            if prev in('text','table','item'): blank()
            out.append('#'*h['lvl']+' '+md(d,h)); prev='head'
            for m in INT.finditer(h['raw']): out.append(link(d,m[1],m[2],n))
            if INT.search(h['raw']) and i+1<len(lines) and lines[i+1].strip(): out.append('')
            i+=1; continue
        if m:=BEG.match(l):
            j,nxt=blockend(lines,i)
            if j==nxt: warn.append(f'{d.fn}:{n+1}: unclosed block, ended at line {j+1}')
            body=lines[i+1:j]; p,_=settle(ind); pad=' '*p
            if m[2].lower()=='quote':
                blank()
                out+=[(pad+'> '+x).rstrip() for x in conv(d,body,n+1)]
                if nxt<len(lines) and lines[nxt].strip(): out.append('')
            else:
                if ind:
                    body=[x.expandtabs(8) for x in body]
                    k=min([len(x)-len(x.lstrip()) for x in body if x.strip()] or [0]); body=[x[k:] for x in body]
                body=[re.sub(r'^(\s*),(\*|#\+)',r'\1\2',x) for x in body]
                f='```'
                while any(f in x for x in body): f+='`'
                lang=m[3].split()[0].lower() if m[3] else ''
                out.append(pad+f+LANG.get(lang,lang)); out+=[(pad+x) if x.strip() else x for x in body]; out.append(pad+f)
            prev='block'; i=nxt; continue
        if re.match(r'\s*#\+(title|options)',l,re.I): i+=1; continue
        if END.match(l): warn.append(f'{d.fn}:{n+1}: stray {l.strip()}'); i+=1; continue
        if re.match(r'\s*\|',l):
            p,_=settle(ind); j=i; rows=[];hl=[]
            while j<len(lines) and re.match(r'\s*\|',lines[j]):
                r=lines[j].strip()
                if re.match(r'\|-[-+|]*$',r): hl.append(len(rows))
                else: rows.append([inline(d,c.strip(),base+j).replace('\\\\vert{}','|').replace('|','\\|') for c in r.strip('|').split('|')] if r.endswith('|') else [inline(d,c.strip(),base+j).replace('\\\\vert{}','|').replace('|','\\|') for c in r[1:].split('|')])
                j+=1
            hl=[x for x in hl if 0<x<len(rows)]
            if not hl or hl[0]!=1: warn.append(f'{d.fn}:{n+1}: table header lines {hl[:1]}')
            w=max(map(len,rows)); blank()
            if not hl and not rows[0][0].startswith('**') and rows[0][0]!='Version': rows.insert(0,['']*w)
            pad=' '*p
            for k,r in enumerate(rows):
                out.append(pad+'| '+' | '.join(r+['']*(w-len(r)))+' |')
                if k==0: out.append(pad+'|'+' --- |'*w)
            if j<len(lines) and lines[j].strip(): out.append('')
            prev='table'; i=j; continue
        if m:=ITEM.match(l):
            p,_=settle(ind); b=m[2]
            if prev=='text' and b[0].isdigit() and not st and int(b[:-1])!=1: blank()
            st.append((ind,p+len(b)+1)); out.append(' '*p+b+' '+inline(d,m[3] or '',n)); prev='item'; i+=1
            if out[-1].endswith('\\\\\\\\'): out[-1]=out[-1][:-4].rstrip()+'  '
            continue
        p,popped=settle(ind)
        if popped and prev in('item','text'): blank()
        t=l.strip()
        if re.match(r'-{5,}$',t): blank(); out.append('---'); prev='text'; i+=1; continue
        if re.match(r'#( |$)',t): t='%% '+inline(d,t[1:].strip(),n)+' %%'
        else:
            t=inline(d,re.sub(r'\s*\\\\$','',t),n)
            t=re.sub(r'^(>|#+(?= )|[-=]+$)',r'\\\1',t)
        out.append(' '*p+t); prev='text'; i+=1
    note()
    return out
def body(d):
    """Markdown lines for d plus units [org0,org1,md0,md1] linking the two."""
    u=[]; out=conv(d,d.lines,0,u); a=0; b=len(out)
    while a<b and not out[a].strip(): a+=1
    while b>a and not out[b-1].strip(): b-=1
    for x in u: x[2]=min(max(x[2],a),b)-a; x[3]=min(max(x[3],a),b)-a
    return out[a:b],u
def front(d,extra=()):
    c=d.fn[:14]; fm=['---',f'id: {d.id}']
    if c.isdigit() and len(c)==14: fm.append(f'created: {c[:4]}-{c[4:6]}-{c[6:8]}T{c[8:10]}:{c[10:12]}:{c[12:14]}')
    if d.name!=d.title and not any(x.startswith('aliases:') for x in extra): fm+=['aliases:',f'  - "{d.title}"']
    return fm+list(extra)+['---','']
