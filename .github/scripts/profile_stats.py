import json
import subprocess
import sys
from collections import Counter
from html import escape
from pathlib import PurePosixPath
from time import sleep


REPOSITORIES = """
query($login: String!, $endCursor: String) {
  user(login: $login) {
    repositories(first: 25, after: $endCursor, privacy: PUBLIC, ownerAffiliations: OWNER, isFork: false) {
      pageInfo { hasNextPage endCursor }
      nodes { nameWithOwner defaultBranchRef { target { oid } } }
    }
  }
}
"""

PULL_REQUESTS = """
query($login: String!, $endCursor: String) {
  user(login: $login) {
    pullRequests(first: 100, after: $endCursor) {
      pageInfo { hasNextPage endCursor }
      nodes {
        id number state changedFiles mergeCommit { oid }
        repository { nameWithOwner visibility owner { login } }
      }
    }
  }
}
"""


LANGUAGES = {
    'TypeScript': ('#3178c6', 'ts tsx mts cts'),
    'JavaScript': ('#f1e05a', 'js jsx mjs cjs'),
    'Vue': ('#41b883', 'vue'), 'Svelte': ('#ff3e00', 'svelte'),
    'Rust': ('#dea584', 'rs'), 'Go': ('#00add8', 'go'),
    'Python': ('#3572a5', 'py pyi pyw'), 'Java': ('#b07219', 'java'),
    'Kotlin': ('#a97bff', 'kt kts'), 'Swift': ('#f05138', 'swift'),
    'PowerShell': ('#5391fe', 'ps1 psm1 psd1'), 'Shell': ('#89e051', 'sh bash zsh'),
    'C': ('#9099a1', 'c h'), 'C++': ('#f34b7d', 'cpp cxx cc hpp hxx hh'),
    'C#': ('#178600', 'cs'), 'Dart': ('#00b4ab', 'dart'), 'Ruby': ('#701516', 'rb'),
    'PHP': ('#4f5d95', 'php'), 'Lua': ('#5555aa', 'lua'), 'SQL': ('#e38c00', 'sql'),
    'HTML': ('#e34c26', 'html htm'), 'CSS': ('#663399', 'css'),
    'SCSS': ('#c6538c', 'scss'), 'Less': ('#1d365d', 'less'),
}
EXTENSIONS = {ext: name for name, (_, exts) in LANGUAGES.items() for ext in exts.split()}
EXCLUDED = {'vendor', 'third_party', 'third-party', 'node_modules', 'bower_components',
            'dist', 'build', 'coverage', 'generated', '__generated__', '.next', 'target'}


def api(*args, payload=None):
    for delay in (0, 2, 5):
        sleep(delay)
        result = subprocess.run(['gh', 'api', *args], input=payload, stdout=subprocess.PIPE)
        if result.returncode == 0:
            return json.loads(result.stdout)
    raise RuntimeError('Incomplete GitHub response; keeping the previous card')


def nodes(login, query, connection):
    cursor = None
    while True:
        payload = {"query": query, "variables": {"login": login, "endCursor": cursor}}
        data = api('graphql', '--input', '-', payload=json.dumps(payload).encode())
        if data.get("errors"):
            raise RuntimeError("Incomplete GitHub response")
        page = data["data"]["user"][connection]
        yield from page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            break
        next_cursor = page["pageInfo"]["endCursor"]
        if not next_cursor or next_cursor == cursor:
            raise RuntimeError("Incomplete pagination")
        cursor = next_cursor


def pages(path):
    separator = '&' if '?' in path else '?'
    return api(f'{path}{separator}per_page=100', '--paginate', '--slurp')


def count_lines(sizes, files):
    for item in files:
        path = PurePosixPath(item['filename'].lower())
        if EXCLUDED.intersection(path.parts[:-1]) or path.name.endswith(
                ('.min.js', '.min.css', '.bundle.js', '.generated.ts', '.pb.go', '.g.cs')):
            continue
        language = EXTENSIONS.get(path.suffix[1:])
        lines = item['additions'] + item['deletions']
        if language and lines:
            sizes[language] += lines


def collect(login):
    sizes = Counter()
    projects = Counter()
    seen = set()
    commits = set()
    for pull in nodes(login, PULL_REQUESTS, "pullRequests"):
        repo = pull["repository"]
        if not repo or repo['visibility'] != 'PUBLIC' or pull['id'] in seen:
            continue
        seen.add(pull['id'])
        name = repo['nameWithOwner']
        path = f"repos/{name}/pulls/{pull['number']}"
        files = [item for page in pages(path + '/files') for item in page]
        if len(files) != pull['changedFiles']:
            raise RuntimeError(f'Incomplete PR files: {path}')
        count_lines(sizes, files)
        if repo['owner']['login'].casefold() == login.casefold():
            for page in pages(path + '/commits'):
                commits.update(item['sha'] for item in page)
            if pull['mergeCommit']:
                commits.add(pull['mergeCommit']['oid'])
        elif pull['state'] == 'MERGED':
            projects[name] += 1
    for repo in nodes(login, REPOSITORIES, 'repositories'):
        name = repo['nameWithOwner']
        branch = repo['defaultBranchRef']
        if not branch or name.casefold() == f'{login}/{login}'.casefold():
            continue
        path = f'repos/{name}/commits'
        for page in pages(f"{path}?author={login}&sha={branch['target']['oid']}"):
            for commit in page:
                sha = commit['sha']
                if len(commit['parents']) > 1 or sha in commits:
                    continue
                commits.add(sha)
                details = pages(f'{path}/{sha}')
                files = [item for part in details for item in part['files']]
                if sum(item['changes'] for item in files) != details[0]['stats']['total']:
                    raise RuntimeError(f'Incomplete commit files: {sha}')
                count_lines(sizes, files)
    if not sizes.total() or not projects:
        raise RuntimeError("No public data; keeping the previous card")
    return sizes, projects


def card(sizes, projects):
    names = sorted(sizes, key=lambda name: (-sizes[name], name))
    groups = [(name, sizes[name], LANGUAGES[name][0]) for name in names[:5]]
    if len(names) > 5:
        groups.append(("其他", sum(sizes[name] for name in names[5:]), "#8b9caf"))
    bars, labels = [], []
    offset = 0
    for index, (name, size, color) in enumerate(groups):
        share = size / sizes.total()
        width = share * 472
        color = escape(color)
        bars.append(f'<rect x="{offset:.2f}" width="{width:.2f}" height="11" fill="{color}"/>')
        offset += width
        left = 322 + (index % 3) * 163
        baseline = 113 + (index // 3) * 32
        labels.append(f'<circle cx="{left}" cy="{baseline - 5}" r="5" fill="{color}"/>')
        label = escape(name)
        labels.append(f'<text x="{left + 11}" y="{baseline}">{label} <tspan class="muted">{share:.1%}</tspan></text>')
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 820 176" width="820" height="176" role="img">
  <title>已合并的外部公开 PR 与贡献语言分布</title>
  <desc>按全部公开 PR 和个人公开非 Fork 仓库默认分支的本人提交统计源码增删行数，排除主页仓库和常见构建产物。</desc>
  <style>
    text {{ font: 14px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; fill: #1f2937 }}
    .head {{ font-size: 17px; font-weight: 600 }} .number {{ font-size: 35px; font-weight: 600 }}
    .muted {{ fill: #576574 }} .line {{ stroke: #d1d9e0 }}
    @media (prefers-color-scheme: dark) {{ text {{ fill: #e6edf3 }} .muted {{ fill: #a6b4c3 }} .line {{ stroke: #394350 }} }}
  </style>
  <rect class="line" x="1" y="1" width="818" height="174" rx="12" fill="none"/>
  <path class="line" d="M286 27V149"/>
  <text class="head" x="28" y="40">开源贡献</text>
  <text class="number" x="28" y="99">{projects.total()}</text>
  <text class="number" x="161" y="99">{len(projects)}</text>
  <text class="muted" x="28" y="134">已合并 PR</text>
  <text class="muted" x="161" y="134">外部仓库</text>
  <text class="head" x="317" y="40">贡献语言分布</text>
  <text class="muted" x="789" y="40" text-anchor="end">公开 PR 与个人提交 · 按代码增删行数</text>
  <g transform="translate(317 64)">
    <clipPath id="bar"><rect width="472" height="11" rx="5.5"/></clipPath>
    <g clip-path="url(#bar)">{''.join(bars)}</g>
  </g>
  {''.join(labels)}
</svg>'''


if __name__ == "__main__":
    sys.stdout.buffer.write((card(*collect(sys.argv[1])) + chr(10)).encode("utf-8"))
