import json
import re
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
        id number state changedFiles mergeCommit { oid } headRefOid headRefName
        headRepository { nameWithOwner }
        repository { nameWithOwner visibility owner { login } }
      }
    }
  }
}
"""


ISSUE_REPOS = ('yetone/magpie',)

ISSUE_COMMENTS = """
query($login: String!, $endCursor: String) {
  user(login: $login) {
    issueComments(first: 60, after: $endCursor) {
      pageInfo { hasNextPage endCursor }
      nodes { createdAt body issue { number repository { nameWithOwner } } }
    }
  }
}
"""

FORK_BRANCHES = """
query($login: String!, $repo: String!, $endCursor: String) {
  repository(owner: $login, name: $repo) {
    visibility parent { nameWithOwner }
    refs(first: 50, refPrefix: "refs/heads/", after: $endCursor) {
      pageInfo { hasNextPage endCursor }
      nodes {
        name target { ... on Commit {
          oid author { user { login } }
          parents(first: 2) { totalCount nodes { oid author { user { login } } } }
        } }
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


def nodes(login, query, connection, upstream=None):
    cursor = None
    while True:
        payload = {"query": query, "variables": {"login": login, "endCursor": cursor}}
        if upstream:
            payload['variables']['repo'] = upstream.split('/')[1]
        data = api('graphql', '--input', '-', payload=json.dumps(payload).encode())
        if data.get("errors"):
            raise RuntimeError("Incomplete GitHub response")
        if upstream:
            fork = data['data']['repository']
            if fork['visibility'] != 'PUBLIC' or (fork['parent'] or {}).get('nameWithOwner') != upstream:
                raise RuntimeError(f'Unexpected fork for {upstream}')
            page = fork[connection]
        else:
            page = data['data']['user'][connection]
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


def commit_login(node):
    return ((node['author'] or {}).get('user') or {}).get('login')


def patch_range(fork, login, head):
    parents = head['parents']
    if parents['totalCount'] != len(parents['nodes']):
        raise RuntimeError('Unsupported merge')
    owned = {head['oid']}
    chain = [(node['oid'], commit_login(node)) for node in parents['nodes']]
    while len(chain) == 1 and chain[0][1] == login:
        sha = chain[0][0]
        owned.add(sha)
        details = api(f'repos/{fork}/commits/{sha}')
        chain = []
        for parent in details['parents']:
            author = api(f"repos/{fork}/commits/{parent['sha']}")['author'] or {}
            chain.append((parent['sha'], author.get('login')))
    owned.update(sha for sha, author in chain if author == login)
    bases = [sha for sha, author in chain if author != login]
    if len(bases) != 1:
        raise RuntimeError(f"Ambiguous patch base: {head['oid']}")
    return bases[0], owned


def submitted_patches(login, upstream, comments):
    repo = upstream.split('/')[1]
    fork = f'{login}/{repo}'
    link = re.compile(r'https://github\.com/(?:' + re.escape(fork)
                      + r'/(?:tree/([^\s)]+)|commit/([a-f0-9]{7,40})\b)|'
                      + re.escape(upstream) + r'/compare/[^\s)]+?\.\.\.'
                      + re.escape(login) + ':(?:' + re.escape(repo) + r':)?([^\s)]+))', re.I)
    submissions = []
    for number, entries in comments.items():
        for date, body in entries:
            for tree, sha, compare in link.findall(body):
                submissions.append((number, date, (tree or compare).rstrip('.,'), sha.lower()))
    selected = {}
    for ref in nodes(login, FORK_BRANCHES, 'refs', upstream):
        branch = ref['name']
        head = ref['target']
        if commit_login(head) != login or not head['parents']['totalCount']:
            continue
        base, owned = patch_range(fork, login, head)
        match = re.match(r'^(?:fix|feat)/(?:issue-)?(\d+)-', branch)
        for number, date, tree, sha in submissions:
            if match and int(match[1]) != number:
                continue
            if tree != branch and not (sha and any(oid.startswith(sha) for oid in owned)):
                continue
            if number not in selected or date > selected[number][0]:
                selected[number] = (date, branch, base, head['oid'], owned)
    for number, (date, branch, base, sha, owned) in selected.items():
        if any(when >= date and re.search(r'\b(?:withdraw|withdrawing|withdrew) my patch\b|撤回我的补丁', body, re.I)
               for when, body in comments[number]):
            continue
        yield number, branch, base, sha, owned


def issue_sizes(login, commits, pr_branches):
    reviews = {repo: {} for repo in ISSUE_REPOS}
    for comment in nodes(login, ISSUE_COMMENTS, 'issueComments'):
        issue = comment['issue']
        if not issue or not issue['repository'] or issue['repository']['nameWithOwner'] not in reviews:
            continue
        comments = reviews[issue['repository']['nameWithOwner']]
        comments.setdefault(issue['number'], []).append((comment['createdAt'], comment['body']))
    sizes = Counter()
    for upstream, comments in reviews.items():
        fork = f"{login}/{upstream.split('/')[1]}"
        count = 0
        for number, branch, base, sha, owned in submitted_patches(login, upstream, comments):
            if (fork, branch) in pr_branches or commits.intersection(owned):
                continue
            diff = api(f'repos/{fork}/compare/{base}...{sha}')
            if (diff['merge_base_commit']['sha'] != base or len(diff['files']) >= 300
                    or len(diff['commits']) != diff['total_commits'] or not diff['commits']):
                raise RuntimeError(f'Incomplete diff for {upstream}#{number}')
            if any((commit['author'] or {}).get('login') != login for commit in diff['commits']):
                raise RuntimeError(f'Mixed authors in {upstream}#{number}')
            commits.update(commit['sha'] for commit in diff['commits'])
            count_lines(sizes, diff['files'])
            count += 1
        if not count:
            raise RuntimeError(f'No verified issue patches for {upstream}')
        print(f'{upstream}: {count} issue patches', file=sys.stderr)
    return sizes


def collect(login):
    sizes = Counter()
    projects = Counter()
    seen = set()
    commits = set()
    pr_branches = set()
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
        if name in ISSUE_REPOS:
            commits.add(pull['headRefOid'])
            if pull['headRepository']:
                pr_branches.add((pull['headRepository']['nameWithOwner'], pull['headRefName']))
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
    if ISSUE_REPOS:
        sizes.update(issue_sizes(login, commits, pr_branches))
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
  <desc>按公开 PR、通过 Issue 送审的公开补丁和个人公开非 Fork 仓库默认分支的本人提交统计源码增删行数。送审补丁不计入已合并 PR。</desc>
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
  <g transform="translate(317 64)">
    <clipPath id="bar"><rect width="472" height="11" rx="5.5"/></clipPath>
    <g clip-path="url(#bar)">{''.join(bars)}</g>
  </g>
  {''.join(labels)}
</svg>'''


if __name__ == "__main__":
    sys.stdout.buffer.write((card(*collect(sys.argv[1])) + chr(10)).encode("utf-8"))
