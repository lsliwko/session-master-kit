#!/usr/bin/env python3
"""Move files of a project to a new layout and correct the references to them.

move-files.py plan  --map MAP.csv [--root R] [--report R.csv]                what would change (nothing is written)
move-files.py apply --map MAP.csv --state DIR [--root R] [--report R.csv]    move, rewrite, keep what undo needs in DIR
move-files.py undo  --state DIR [--root R]                                   put everything back (refuses when a file changed since)

R is the project that holds this kit unless --root names another folder. MAP.csv: two columns `old,new`, paths relative to the root,
a file or a folder per row; the longest row wins. A new place that something holds now is refused (move in two maps). A third column `generated` names a file that does not exist yet: only the
references to it are corrected. A row `folder,folder` says that references to the folder stay, although files below it move.
Files of the kit itself are neither moved nor changed (its settings file, plugins/ and briefs/ belong to the project and are corrected).
--keep GLOB           move, but change nothing inside (records of the past, texts about another repository)
--links-only GLOB     correct only Markdown links
--absolute-only GLOB  correct only paths written with the root's own absolute path
--skip GLOB           do not read at all (also always: .git/*, *.jsonl, *.csv)
--root-var NAME       a variable that stands for the root in `$NAME/path` (repeatable; variables set from the script's own place are found)
The report lists the references the tool could not decide. DIR must be outside the root."""
import argparse, csv, fnmatch, hashlib, json, os, posixpath, re, shutil, sys

sys.dont_write_bytecode = True
TEXT = ('.md', '.py', '.sh', '.json', '.toml', '.mjs', '.js', '.txt', '.tex', '.yml', '.yaml', '.html', '.bat', '.cmd', '.ps1', '.gitignore')
ROOT_VARS = {'CLAUDE_PROJECT_DIR', 'GEMINI_PROJECT_DIR', 'CODEX_PROJECT_DIR'}
norm = posixpath.normpath
join = lambda *p: norm('/'.join(x for x in p if x) or '.')
parent = lambda p, n=1: p if n == 0 or p in ('', '.') else parent(posixpath.dirname(p) or '.', n - 1)
depth = lambda p: 0 if p == '.' else p.count('/') + 1


class Layout:
	def __init__(self, root, rows):
		self.root = os.path.abspath(root).replace(os.sep, '/')
		self.files, self.dirs = set(), {'.'}
		for d, ds, fs in os.walk(self.root):
			ds[:] = [x for x in ds if x not in ('.git', '__pycache__')]
			rel = os.path.relpath(d, self.root).replace(os.sep, '/')
			self.dirs.add(rel)
			self.files.update(join(rel, f) for f in fs)
			self.files.update(join(rel, x) for x in ds if os.path.islink(os.path.join(d, x)))
		self.virtual = {norm(r[0]) for r in rows if r[2:] == ('generated',)} - self.files
		for f in self.virtual:
			self.files.add(f)
			self.dirs.update(parent(f, i) for i in range(1, depth(f)))
		rows = [(norm(r[0]), norm(r[1])) for r in rows]
		for o, n in rows:
			if o.startswith(('..', '/')) or n.startswith(('..', '/')) or o == '.':
				raise SystemExit('map: paths are relative to the root: %s -> %s' % (o, n))
		self.rows = dict(rows)
		if len(self.rows) != len(rows):
			raise SystemExit('map: an old path is named twice')
		missing = [o for o in self.rows if o not in self.files and o not in self.dirs]
		if missing:
			raise SystemExit('map: not there: ' + ', '.join(missing[:8]))
		self.moves = {f: self.row(f) for f in self.files if self.row(f) != f}
		targets = {}
		for f in self.files:
			t = self.moves.get(f, f)
			if t in targets:
				raise SystemExit('map: two files would become %s: %s, %s' % (t, targets[t], f))
			targets[t] = f
		# a place that something holds now cannot take a file, also when that file moves away: neither apply nor undo could order it
		taken = sorted(t for f, t in self.moves.items() if f not in self.virtual and (t in self.files or t in self.dirs))
		if taken:
			raise SystemExit('map: a new place is taken (move in two maps): ' + ', '.join(taken[:8]))
		# a folder is mapped by its own row or a row above it; one whose files all went to one place follows them
		self.dirmap, self.split = {}, set()
		for d in sorted(self.dirs, key=depth, reverse=True):
			if d == '.':
				continue
			if d in self.rows or self.row(d) != d:
				self.dirmap[d] = self.row(d)
				continue
			inside = [f for f in self.files if f.startswith(d + '/')]
			moved = [f for f in inside if f in self.moves]
			if not moved:
				continue
			places = {self.moves.get(f, f)[:-(len(f) - len(d))] if self.moves.get(f, f).endswith(f[len(d):]) else None for f in inside}
			if len(places) == 1 and None not in places:
				self.dirmap[d] = places.pop()
			elif len(moved) == len(inside):
				self.split.add(d)
		self.newdirs = {parent(t, i) for t in targets for i in range(depth(t))}

	def row(self, p):
		parts = p.split('/')
		for i in range(len(parts), 0, -1):
			k = '/'.join(parts[:i])
			if k in self.rows:
				return join(self.rows[k], *parts[i:])
		return p

	def known(self, p):
		return p in self.files or p in self.dirs

	def new(self, p):
		"""New place of an existing file or folder (itself when it stays)."""
		if p in self.files:
			return self.moves.get(p, p)
		return self.dirmap.get(p, self.row(p))

	def new_any(self, p):
		"""(new path, why-not). Longest existing part is mapped, the rest (a file that does not exist) is kept."""
		if self.known(p):
			return (p, 'split folder') if p in self.split else (self.new(p), None)
		parts = p.split('/')
		for i in range(len(parts) - 1, 0, -1):
			k = '/'.join(parts[:i])
			if self.known(k):
				if i == 1 and self.new(k) == k:
					break
				if k in self.split:
					return p, 'missing file in a split folder'
				return join(self.new(k), *parts[i:]), None
		return p, None


class Rewriter:
	def __init__(self, layout, src, text, mode, root_vars):
		self.L, self.src, self.mode, self.text = layout, src, mode, text
		self.dst = layout.moves.get(src, src)
		self.old_dir, self.new_dir = posixpath.dirname(src) or '.', posixpath.dirname(self.dst) or '.'
		self.root_vars = ROOT_VARS | set(root_vars)
		self.done, self.open = [], []	# spans already decided; (line, kind, text)

	def note(self, pos, kind, what):
		self.open.append((self.text.count('\n', 0, pos) + 1, kind, what[:200]))

	def sub(self, pattern, fn, flags=0):
		out, last, spans = [], 0, []
		delta = 0
		for m in re.finditer(pattern, self.text, flags):
			if any(m.start() < e and s < m.end() for s, e in self.done):
				continue
			r = fn(m)
			if r is None:
				continue
			out.append(self.text[last:m.start()])
			out.append(r)
			spans.append((m.start() + delta, m.start() + delta + len(r), m.start(), m.end()))
			delta += len(r) - (m.end() - m.start())
			last = m.end()
		if not spans:
			return
		out.append(self.text[last:])

		def moved(x):
			return x + sum((s[1] - s[0]) - (s[3] - s[2]) for s in spans if s[3] <= x)
		self.done = [(moved(s), moved(e)) for s, e in self.done] + [(s[0], s[1]) for s in spans]
		self.text = ''.join(out)

	# Markdown links
	def links(self):
		L = self.L

		def fn(m):
			q, frag = (m[2].split('#', 1) + [None])[:2]
			if not q or re.match(r'[a-z]+:|~|<|\$', q):
				return None
			if q.startswith('/'):
				if not q.startswith(L.root + '/'):
					return m[0]	# another repository: decided, stays
				k = norm(q[len(L.root) + 1:])
				if not L.known(k):
					return None
				t = L.root + '/' + L.new(k)
			else:
				if self.mode == 'absolute':
					return m[0]
				k = join(self.old_dir, q)
				if k.startswith('..'):
					return m[0]
				if not L.known(k):
					return None
				t = posixpath.relpath(L.new(k), self.new_dir) + ('/' if q.endswith('/') else '')
				if norm(t) == norm(q):
					return m[0]
			return m[1] + t + ('' if frag is None else '#' + frag) + ')'
		self.sub(r'(\]\()([^)\s]+)\)', fn)

	# variables that hold a folder computed from the script's own place: (old place, place now)
	def now(self, old, levels):
		"""Where an own-place expression points after it was corrected; it stays `levels` up when it was not."""
		if old.startswith('..'):
			return parent(self.new_dir, levels)
		new, why = self.L.new_any(old)
		return parent(self.new_dir, levels) if why else new

	def target(self, old):
		"""New place of what a variable expression pointed at; None when it cannot be told."""
		if old.startswith('..'):
			return None
		new, why = self.L.new_any(old)
		if why == 'split folder' and old in self.L.newdirs:
			return old
		return None if why else new

	@staticmethod
	def way(start, end):
		"""(levels up, parts down) from one folder to another."""
		common = posixpath.commonpath(['' if start == '.' else start, '' if end == '.' else end]) or '.'
		return depth(start) - depth(common), [] if end == common else posixpath.relpath(end, common).split('/')

	def python_vars(self, source):
		q = r'''(?:"(?:\.\.|[\w.-]+)"|'(?:\.\.|[\w.-]+)')'''
		strings = lambda t: [a or b for a, b in re.findall(r'''"([\w.-]+)"|'([\w.-]+)\'''', t or '')]
		own_os = r'((?:os\.path\.dirname\()+)(?:os\.path\.(?:abspath|realpath)\(__file__\)|__file__)\)+'
		own_pl = r'(?:pathlib\.)?Path\(__file__\)(?:\.resolve\(\)|\.absolute\(\))?(?:\.parents\[(\d)\]|((?:\.parent\b)+))'
		held = {}
		for m in re.finditer(r'(?m)^[ \t]*([A-Za-z_]\w*)[ \t]*=[ \t]*(.+?)[ \t]*$', source):
			name, value = m[1], m[2]
			x = re.fullmatch(own_os, value)
			y = re.fullmatch(own_pl, value)
			if x or y:
				n = x[1].count('dirname(') if x else int(y[1]) + 1 if y[1] is not None else y[2].count('.parent')
				old = parent(self.old_dir, n - 1)
				held[name] = (old, self.now(old, n - 1))
				continue
			x = re.fullmatch(r'([A-Za-z_]\w*)((?:\.parent\b)+)', value)
			y = re.fullmatch(r'((?:os\.path\.dirname\()+)([A-Za-z_]\w*)\)+', value)
			if x and x[1] in held or y and y[2] in held:
				base, n = (x[1], x[2].count('.parent')) if x else (y[2], y[1].count('dirname('))
				old = parent(held[base][0], n)
				new = self.target(old)
				if new is not None:
					held[name] = (old, new)
		if not held:
			return
		names = '|'.join(map(re.escape, held))

		def solve(m, name, ups, parts):
			old, now = held[name]
			while parts and parts[0] == '..':
				ups, parts = ups + 1, parts[1:]
			if not ups and not parts:
				return None
			full = join(parent(old, ups), *parts)
			new = self.target(full)
			if new is None:
				self.note(m.start(), 'path below a variable into a split folder', m[0])
				return None
			got = self.way(now, new)
			return None if got == (ups, parts) else got

		def pathlib_(m):
			ups = int(m[2]) + 1 if m[2] is not None else (m[3] or '').count('.parent')
			got = solve(m, m[1], ups, strings(m[4]))
			if got is None:
				return None
			up, parts = got
			return m[1] + '.parent' * up + ''.join(' / "%s"' % p for p in parts)
		self.sub(r'(?<![\w.])(%s)\b(?:\.parents\[(\d)\]|((?:\.parent\b)+))?((?:\s*/\s*%s)*)' % (names, q), pathlib_)

		def dirname(m):
			got = solve(m, m[2], m[1].count('dirname('), [])
			if got is None or len(m[3]) < m[1].count('dirname('):
				return None
			up, parts = got
			expr = 'os.path.dirname(' * up + m[2] + ')' * up
			if parts:
				expr = 'os.path.join(%s, %s)' % (expr, ', '.join('"%s"' % p for p in parts))
			return expr + m[3][m[1].count('dirname('):]
		self.sub(r'((?:os\.path\.dirname\()+)(%s)(\)+)' % names, dirname)

		def joined(m):
			got = solve(m, m[2], 0, strings(m[3]))
			if got is None:
				return None
			up, parts = got
			return m[1] + 'os.path.dirname(' * up + m[2] + ')' * up + ''.join(', "%s"' % p for p in parts)
		self.sub(r'(os\.path\.join\(\s*)(%s)\b((?:\s*,\s*%s)+)' % (names, q), joined)

	# scripts: places computed from the script's own place
	def relative(self, full_old):
		"""(levels up from the script's new folder, rest) of an old place; None when it cannot be told."""
		full_new, why = self.L.new_any(full_old)
		if why:
			return None
		common = posixpath.commonpath([self.new_dir if self.new_dir != '.' else '', '' if full_new == '.' else full_new]) or '.'
		up = depth(self.new_dir) - depth(common)
		rest = '' if full_new == common else posixpath.relpath(full_new, common)
		return up, rest

	def place(self, pos, what, ups, parts):
		"""New (levels up, parts) for the old `ups` levels above the script's folder + parts; None = leave it."""
		base = parent(self.old_dir, ups)
		if depth(self.old_dir) < ups:
			return None	# above the root: another repository or the machine
		full = join(base, *parts)
		if full.startswith('..'):
			return None
		if not parts and base != '.' and base not in self.L.dirmap and depth(base) < depth(self.old_dir):
			if any(f.startswith(base + '/') for f in self.L.moves) and self.new_dir != self.old_dir:
				self.note(pos, 'base folder whose files moved', what)
		got = self.relative(full)
		if got is None:
			self.note(pos, 'computed path into a split folder', what)
			return None
		up, rest = got
		new_parts = rest.split('/') if rest else []
		return None if (up, new_parts) == (ups, parts) else (up, new_parts)

	def python(self):
		tail = r'''((?:\s*,\s*(?:"[\w.-]+"|'[\w.-]+'))*)'''

		def parts_of(s):
			return [a or b for a, b in re.findall(r'''"([\w.-]+)"|'([\w.-]+)\'''', s)]

		def dirname(m):
			n = m[1].count('dirname(')
			tail_text = m[4]
			closing = m[3]
			if len(closing) < n:
				return None
			inner = closing[n:]
			# parts follow only when the whole dirname chain is one argument of a join
			parts = [] if inner else parts_of(tail_text)
			got = self.place(m.start(), m[0], n - 1, parts)
			if got is None:
				return None
			up, new_parts = got
			expr = 'os.path.dirname(' * (up + 1) + m[2] + ')' * (up + 1) + inner
			if inner or not parts:
				if new_parts:
					expr = 'os.path.join(%s, %s)' % (expr, ', '.join('"%s"' % p for p in new_parts))
				return expr + tail_text
			return expr + ''.join(', "%s"' % p for p in new_parts)
		self.sub(r'((?:os\.path\.dirname\()+)(os\.path\.(?:abspath|realpath)\(__file__\)|__file__)(\)+)' + tail, dirname)

		def pathlib_(m):
			n = int(m[2]) + 1 if m[2] is not None else m[3].count('.parent')
			parts = [a or b for a, b in re.findall(r'''"([\w.-]+)"|'([\w.-]+)\'''', m[4])]
			got = self.place(m.start(), m[0], n - 1, parts)
			if got is None:
				return None
			up, new_parts = got
			return m[1] + '.parents[%d]' % up + ''.join(' / "%s"' % p for p in new_parts)
		self.sub(r'''((?:pathlib\.)?Path\(__file__\)(?:\.resolve\(\)|\.absolute\(\))?)(?:\.parents\[(\d)\]|((?:\.parent\b)+))((?:\s*/\s*(?:"[\w.-]+"|'[\w.-]+'))*)''', pathlib_)

	def shell(self):
		source = self.text
		own = r'''\$\(dirname\s+(?:--\s+)?"?\$(?:0|\{0\}|\{BASH_SOURCE(?:\[0\])?\}|BASH_SOURCE)"?\)'''
		tail = r'((?:/(?:\.\.|[\w.-]+))*)'
		levels = {}	# variable -> old folder it holds

		def split(t):
			seg = [x for x in t.split('/') if x]
			ups = 0
			while seg and seg[0] == '..':
				ups, seg = ups + 1, seg[1:]
			return ups, seg

		def render(up, parts):
			return '/..' * up + ''.join('/' + p for p in parts)

		own_dir = lambda ups, seg: (join(parent(self.old_dir, ups), *seg), self.now(join(parent(self.old_dir, ups), *seg), ups if not seg else 0))
		for m in re.finditer(r'(?m)\b([A-Za-z_]\w*)=(.*)$', source):
			value = m[2]
			x = re.search(own + tail, value)
			if x:
				ups, seg = split(x[1])
				if ups <= depth(self.old_dir):
					levels[m[1]] = own_dir(ups, seg)
				continue
			x = re.search(r'\$\(dirname\s+"?\$\{?([A-Za-z_]\w*)\}?"?\)', value)
			if x and x[1] in levels:
				old, ups, seg = parent(levels[x[1]][0]), 0, []
			else:
				x = re.search(r'\$\{?([A-Za-z_]\w*)\}?' + tail + r'"?\s*&&\s*pwd', value)
				if not x or x[1] not in levels:
					continue
				ups, seg = split(x[2])
				old = join(parent(levels[x[1]][0], ups), *seg)
			new = self.target(old)
			if new is not None:
				levels[m[1]] = (old, new)

		def direct(m):
			ups, seg = split(m[2])
			got = self.place(m.start(), m[0], ups, seg)
			return None if got is None else m[1] + render(*got)
		self.sub('(' + own + ')' + tail, direct)

		def dirname_of(m):
			name = m[1]
			if name not in levels:
				return None
			old, now = levels[name]
			new = self.target(parent(old))
			if new is None:
				self.note(m.start(), 'path below a variable into a split folder', m[0])
				return None
			up, parts = self.way(now, new)
			if (up, parts) == (1, []):
				return None
			if parts:
				return '$%s%s' % (name, render(up, parts))
			expr = '$' + name
			for _ in range(up):
				expr = '$(dirname "%s")' % expr
			return expr
		self.sub(r'\$\(dirname\s+"?\$\{?([A-Za-z_]\w*)\}?"?\)', dirname_of)

		def variable(m):
			name = m[2] or m[3]
			if name not in levels or not m[4]:
				return None
			old, now = levels[name]
			ups, seg = split(m[4])
			full = join(parent(old, ups), *seg)
			if full.startswith('..'):
				return None
			new = self.target(full)
			if new is None:
				self.note(m.start(), 'path below a variable into a split folder', m[0])
				return None
			up, rest = self.way(now, new)
			return None if (up, rest) == (ups, seg) else m[1] + render(up, rest)
		self.sub(r'(\$\{([A-Za-z_]\w*)\}|\$([A-Za-z_]\w*))' + tail, variable)
		self.root_vars |= {k for k, v in levels.items() if v[0] == '.'}

	def imports(self):
		def fn(m):
			k = join(self.old_dir, m[2])
			if k.startswith('..') or not self.L.known(k):
				return None
			t = posixpath.relpath(self.L.new(k), self.new_dir)
			t = t if t.startswith('.') else './' + t
			return None if t == m[2] else m[1] + t + m[1]
		self.sub(r'''(["'])(\.\.?/[\w./-]+)\1''', fn)

	# "docs", "x" and / "docs" / "x"
	def parts(self):
		tops = sorted({f.split('/')[0] for f in self.L.moves if '/' in f})
		if not tops:
			return
		one = r'''(?:"[\w.-]+"|'[\w.-]+')'''
		pat = r'''(?:"(?:%s)"|'(?:%s)')(?:(\s*,\s*|\s*/\s*)%s)+''' % ('|'.join(map(re.escape, tops)), '|'.join(map(re.escape, tops)), one)

		def fn(m):
			names = [x[1:-1] for x in re.findall(one, m[0])]
			sep = m[1]
			p = join(*names)
			q, why = self.L.new_any(p)
			if why:
				self.note(m.start(), why, m[0])
				return None
			if q == p:
				return None
			quote = m[0][0]
			return sep.join(quote + x + quote for x in q.split('/'))
		self.sub(pat, fn)

	# plain paths in any text
	def plain(self):
		L = self.L
		foreign = {m[1] for m in re.finditer(r'''(?m)^\s*(?:export\s+)?([A-Za-z_]\w*)\s*=\s*[rf]?["']?(/[^"'\s]*|~[^"'\s]*)''', self.text)
		           if not (m[2] + '/').startswith(L.root + '/')}
		token = r'(?<![\w.~/$\-}{])((?:\$\{[A-Za-z_]\w*(?::-\$[A-Za-z_]\w*)?\}|\$[A-Za-z_]\w*|\{[\w.]+\}|%s|~|\.)?/?[\w.-]+(?:/[\w.-]+)*/?)'

		def fn(m):
			t = m[1].rstrip('.')
			tail = m[1][len(t):]
			slash = '/' if t.endswith('/') else ''
			t = t.rstrip('/')
			prefix, rest = '', t
			home = os.path.expanduser('~')
			short = '~' + L.root[len(home):] if L.root.startswith(home + '/') else None
			absolute = False
			for r in (L.root, short):
				if r and rest.startswith(r + '/'):
					prefix, rest, absolute = r + '/', rest[len(r) + 1:], True
					break
			else:
				x = re.match(r'(\$\{[A-Za-z_]\w*(?::-\$[A-Za-z_]\w*)?\}|\$[A-Za-z_]\w*|\{[\w.]+\}|%s|\.)/', rest)
				if x:
					name = re.sub(r'[\${}]', '', x[1]).split(':')[0]
					if name in foreign:
						return None
					if x[1][0] == '$' and name not in self.root_vars:
						return None
					prefix, rest = x[0], rest[len(x[0]):]
				elif rest.startswith('/'):
					before = self.text[max(0, m.start() - 12):m.start()]
					y = re.search(r'''([A-Za-z_][\w.]*)\s*\+\s*["']$''', before)
					if not y and not re.search(r'''\+\s*["']$''', before):
						return None
					if y and y[1].split('.')[-1] in foreign:
						return None
					prefix, rest = '/', rest[1:]
				elif rest.startswith('~'):
					return None
			if self.mode == 'absolute' and not absolute:
				return None
			rest = rest.rstrip('/')
			if not rest or rest.startswith(('.' + '/', '..')):
				return None
			if '/' not in rest and not (rest in L.moves and '.' in rest):
				return None
			new, why = L.new_any(norm(rest))
			if why:
				self.note(m.start(), why, t)
				return None
			if new == norm(rest):
				return None
			return prefix + new + slash + tail
		self.sub(token, fn)

	def patterns(self):
		tops = sorted({f.split('/')[0] for f in self.L.moves if '/' in f})
		if not tops:
			return
		for m in re.finditer(r'(?<![\w./-])(?:%s)/[\w./-]*(?:<[^>\n ]*>|\*|\$\{?\w+\}?|\{\w*\}|%%s)[\w./*<>-]*' % '|'.join(map(re.escape, tops)), self.text):
			head = re.match(r'[\w./-]*/', m[0])[0].rstrip('/')
			if self.L.rows.get(head) == head:
				continue
			if head in self.L.split or head in self.L.dirmap or any(f.startswith(head + '/') for f in self.L.moves):
				self.note(m.start(), 'name pattern over a folder whose files moved', m[0])

	def computed(self):
		if self.src in self.L.moves and self.src.endswith(('.py', '.sh', '.mjs')):
			for m in re.finditer(r'''(?m)^.*(["']\.\.["']|\.\./\.\.|__file__.*\.\.).*$''', self.text):
				if not any(m.start() < e and s < m.end() for s, e in self.done):
					self.note(m.start(), 'path with ".." left as it is', m[0].strip())

	def run(self):
		if self.src.endswith('.md'):
			self.links()
		if self.mode != 'links':
			if self.mode == 'all':
				if self.src.endswith('.py'):
					source = self.text
					self.python()
					self.python_vars(source)
				if self.src.endswith('.sh'):
					self.shell()
				if self.src.endswith(('.mjs', '.js')):
					self.imports()
				self.parts()
			self.plain()
			if self.mode == 'all':
				self.patterns()
				self.computed()
		return self.text


def kit_part(root, kit=None):
	"""The kit folder of this tool as a path relative to ROOT, "" when the root does not hold it."""
	kit = kit or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
	rel = os.path.relpath(os.path.realpath(kit), os.path.realpath(root)).replace(os.sep, '/')
	return '' if rel == '.' or rel == '..' or rel.startswith('../') else rel


def kit_file(kit, path):
	"""True when PATH is a file of the kit folder KIT that the project does not own (its settings, plugins and briefs are its own)."""
	if not kit or not (path == kit or path.startswith(kit + '/')):
		return False
	part = path[len(kit) + 1:].split('/')[0]
	return part not in ('plugins', 'briefs', 'session-master.json', 'session-master-config.json', 'session-master.example.json')


def read_map(path):
	with open(path, encoding='utf-8-sig', newline='') as f:
		rows = [r for r in csv.reader(f) if r]
	if rows and rows[0][:2] == ['old', 'new']:
		rows = rows[1:]
	return [(r[0], r[1], *r[2:3]) for r in rows]


def plan(layout, a):
	changes, notes = {}, []
	match = lambda p, globs: any(fnmatch.fnmatch(p, g) for g in globs)
	kit = kit_part(layout.root)
	for src in sorted(layout.files):
		if kit_file(kit, src):
			continue
		full = os.path.join(layout.root, src)
		if src in layout.virtual or match(src, a.skip) or os.path.islink(full) or not (src.endswith(TEXT) or os.path.basename(src) == '.gitignore'):
			continue
		if match(src, a.keep):
			continue
		mode = 'links' if match(src, a.links_only) else 'absolute' if match(src, a.absolute_only) else 'all'
		with open(full, encoding='utf-8', errors='surrogateescape', newline='') as f:
			text = f.read()
		w = Rewriter(layout, src, text, mode, a.root_var)
		new = w.run()
		if new != text:
			changes[src] = new
		notes += [(layout.moves.get(src, src), *n) for n in w.open]
	return changes, notes


sha = lambda p: hashlib.sha256(open(p, 'rb').read()).hexdigest() if os.path.isfile(p) else None


def rename(root, pairs):
	for old, new in pairs:
		target = os.path.join(root, new)
		if os.path.lexists(target):
			raise SystemExit('stopped: already there: ' + new)
		os.makedirs(os.path.dirname(target), exist_ok=True)
		os.rename(os.path.join(root, old), target)


def prune(root, folders):
	for d in sorted(folders, key=len, reverse=True):
		while d and d != '.':
			try:
				os.rmdir(os.path.join(root, d))
			except OSError:
				break
			d = posixpath.dirname(d)


def main():
	p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	p.add_argument('command', choices=('plan', 'apply', 'undo'))
	p.add_argument('--root', default=os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
	               help='project folder (default: the one with this kit)')
	p.add_argument('--map')
	p.add_argument('--state')
	p.add_argument('--report')
	for name in ('keep', 'links-only', 'absolute-only', 'skip', 'root-var'):
		p.add_argument('--' + name, action='append', default=[])
	a = p.parse_args()
	a.skip += ['.git/*', '*.jsonl', '*.csv']
	root = os.path.abspath(a.root)
	if a.command != 'plan':
		if not a.state or (os.path.realpath(a.state) + os.sep).startswith(os.path.realpath(root) + os.sep):
			sys.exit('--state must name a folder outside the root')
	journal = os.path.join(a.state or '', 'journal.json')
	if a.command == 'undo':
		with open(journal, encoding='utf-8') as f:
			j = json.load(f)
		changed = [n for n, h in j['after'].items() if sha(os.path.join(root, n)) != h]
		if changed:
			sys.exit('nothing changed: edited since the move: ' + ', '.join(changed[:8]))
		taken = [o for o, n in j['moves'] if os.path.lexists(os.path.join(root, o))]
		if taken:
			sys.exit('nothing changed: the old place is taken: ' + ', '.join(taken[:8]))
		rename(root, [(n, o) for o, n in j['moves']])
		for old, blob in j['before'].items():
			shutil.copyfile(os.path.join(a.state, blob), os.path.join(root, old))
		prune(root, j['made'])
		print('put back: %d moves, %d texts' % (len(j['moves']), len(j['before'])))
		return
	if not a.map:
		sys.exit('--map is needed')
	rows = read_map(a.map)
	kit = kit_part(root)
	held = [r[0] + ' -> ' + r[1] for r in rows if any(kit and (kit_file(kit, norm(x)) or kit.startswith(norm(x) + '/')) for x in r[:2])]
	if held:
		sys.exit('nothing changed: the map moves files of the kit: ' + ', '.join(held[:8]))
	layout = Layout(root, rows)
	changes, notes = plan(layout, a)
	print('moves %d, texts to change %d, not decided %d' % (len(set(layout.moves) - layout.virtual), len(changes), len(notes)))
	if a.report:
		with open(a.report, 'w', encoding='utf-8-sig', newline='') as f:
			w = csv.writer(f, quoting=csv.QUOTE_ALL)
			w.writerow(['file (new place)', 'line', 'why', 'text'])
			w.writerows(notes)
	if a.command == 'plan':
		return
	if os.path.exists(journal):
		sys.exit('nothing changed: this state folder holds a journal already')
	os.makedirs(os.path.join(a.state, 'blobs'), exist_ok=True)
	before = {}
	for i, src in enumerate(sorted(changes)):
		before[src] = 'blobs/%d' % i
		shutil.copyfile(os.path.join(root, src), os.path.join(a.state, before[src]))
	made = sorted({parent(n, i) for o, n in layout.moves.items() if o not in layout.virtual for i in range(1, depth(n))} - layout.dirs)
	j = {'moves': sorted((o, n) for o, n in layout.moves.items() if o not in layout.virtual), 'before': before, 'made': made, 'after': {}}

	def save():
		with open(journal + '.new', 'w', encoding='utf-8') as f:
			json.dump(j, f)
		sys.dont_write_bytecode = True
		sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))	# the kit folder
		from smk.base import platform_compat
		platform_compat.replace_atomic(journal + '.new', journal)
	save()
	emptied = {posixpath.dirname(o) for o, n in j['moves']}
	rename(root, j['moves'])
	for src, text in changes.items():
		new = layout.moves.get(src, src)
		with open(os.path.join(root, new), 'r+', encoding='utf-8', errors='surrogateescape', newline='') as f:
			f.write(text)
			f.truncate()
		j['after'][new] = sha(os.path.join(root, new))
	prune(root, emptied)
	save()
	print('applied; undo: move-files.py undo --root %s --state %s' % (root, a.state))


if __name__ == '__main__':
	main()
