import re
from pathlib import Path


class TaskDiagnostics:
    ansi = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')
    ts = re.compile(r'^(.+?)(?:\((\d+),(\d+)\)|:(\d+):(\d+))\s*[-:]?\s*error (TS\d+):\s*(.*)$')
    trace = re.compile(r'^(.+?\.py):(\d+)(?::(\d+))?:\s*(.+)$')
    summary = re.compile(r'^(FAILED|ERROR) (.+?\.py)(::.+?)?(?: - (.*))?$')

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.entries = []
        self.pending = b''
        self.header = None
        self.locations = {}
        self.truncated = False

    def feed(self, chunk):
        lines = (self.pending + chunk).split(b'\n')
        self.pending = lines.pop()[-8192:]
        for line in lines:
            self.line(self.ansi.sub('',line[:8192].decode('utf-8','replace')).strip())

    def path(self, raw):
        try:
            return (self.root / raw).resolve().relative_to(self.root).as_posix()
        except (ValueError, OSError, RuntimeError):
            return None

    def add(self, source, path, message, *, line=None, column=None, test=None, code=None):
        entry = dict(source=source,path=path,line=int(line) if line else None,column=int(column) if column else None,
                     test=test,code=code,message=(message or '')[:600])
        if entry not in self.entries:
            if len(self.entries)<100: self.entries.append(entry)
            else: self.truncated=True

    def line(self, text):
        match=self.ts.match(text)
        if match:
            raw,row,col,pretty_row,pretty_col,code,message=match.groups()
            self.add('typescript',self.path(raw),message,line=row or pretty_row,column=col or pretty_col,code=code)
            return
        header=re.fullmatch(r'_+\s+(.+?)\s+_+',text)
        if header:
            self.header=header[1]; return
        trace=self.trace.match(text)
        if trace:
            raw,row,col,message=trace.groups(); path=self.path(raw)
            if self.header and len(self.locations)<100:
                self.locations[(path,self.header)]=(row,col,message)
            self.add('pytest',path,message,line=row,column=col,test=self.header)
            return
        match=self.summary.match(text)
        if match:
            _,raw,suffix,message=match.groups(); path=self.path(raw)
            node=(path or Path(raw).name)+(suffix or '')
            header=(suffix or '').removeprefix('::').replace('::','.')
            row,col,detail=self.locations.get((path,header),(None,None,None))
            self.add('pytest',path,message or detail,line=row,column=col,test=node)
