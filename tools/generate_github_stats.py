#!/usr/bin/env python3
"""
Generate a self-hosted, theme-aware GitHub stats SVG (assets/github-stats.svg)
using only the Python standard library and GitHub's GraphQL API.

Eliminates third-party stats card outages and shared API rate limits.
Exits non-zero on API errors so the last good committed SVG is never overwritten.

Usage:
    GITHUB_TOKEN=$(gh auth token) python3 tools/generate_github_stats.py
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.request
from xml.sax.saxutils import escape

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
OUTPUT_SVG = os.path.join(ROOT, 'assets', 'github-stats.svg')
README_PATH = os.path.join(ROOT, 'README.md')
USERNAME = os.environ.get('GITHUB_USERNAME', 'DearDhruv')
GRAPHQL_URL = 'https://api.github.com/graphql'

STATS_QUERY = """
query($login: String!, $cursor: String) {
  user(login: $login) {
    login
    followers { totalCount }
    publicRepos: repositories(privacy: PUBLIC, ownerAffiliations: OWNER) { totalCount }
    pullRequests { totalCount }
    issues { totalCount }
    contributionsCollection {
      totalCommitContributions
      restrictedContributionsCount
      contributionCalendar {
        totalContributions
      }
    }
    repositories(
      first: 100
      after: $cursor
      ownerAffiliations: OWNER
      privacy: PUBLIC
      orderBy: { field: UPDATED_AT, direction: DESC }
    ) {
      pageInfo { hasNextPage endCursor }
      nodes {
        name
        isFork
        stargazerCount
        forkCount
        languages(first: 10, orderBy: { field: SIZE, direction: DESC }) {
          edges {
            size
            node { name color }
          }
        }
      }
    }
  }
}
"""


def graphql_request(token: str, query: str, variables: dict) -> dict:
    payload = json.dumps({'query': query, 'variables': variables}).encode('utf-8')
    req = urllib.request.Request(
        GRAPHQL_URL,
        data=payload,
        method='POST',
        headers={
            'Authorization': f'bearer {token}',
            'Content-Type': 'application/json',
            'User-Agent': 'DearDhruv-profile-stats-generator',
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', errors='replace')[:500]
        raise RuntimeError(f'GitHub GraphQL HTTP {exc.code}: {detail}') from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f'GitHub GraphQL network error: {exc}') from exc

    if body.get('errors'):
        raise RuntimeError(f'GitHub GraphQL errors: {body["errors"]}')
    return body['data']['user']


def fetch_stats(token: str, username: str) -> dict:
    cursor = None
    repos = []
    user_meta = None

    while True:
        user = graphql_request(token, STATS_QUERY, {'login': username, 'cursor': cursor})
        if user_meta is None:
            user_meta = user
        repo_conn = user['repositories']
        repos.extend(repo_conn['nodes'])
        if not repo_conn['pageInfo']['hasNextPage']:
            break
        cursor = repo_conn['pageInfo']['endCursor']

    total_stars = sum(r['stargazerCount'] for r in repos)
    total_forks = sum(r['forkCount'] for r in repos)

    lang_totals: dict[str, tuple[int, str]] = {}
    for repo in repos:
        if repo.get('isFork'):
            continue
        for edge in repo['languages']['edges']:
            name = edge['node']['name']
            color = edge['node']['color'] or '#8b949e'
            prev_size = lang_totals.get(name, (0, color))[0]
            lang_totals[name] = (prev_size + edge['size'], color)

    sorted_langs = sorted(lang_totals.items(), key=lambda item: item[1][0], reverse=True)
    total_bytes = sum(size for _, (size, _) in sorted_langs) or 1
    top_langs = [
        (name, color, size / total_bytes * 100.0)
        for name, (size, color) in sorted_langs[:6]
    ]

    contrib = user_meta['contributionsCollection']
    return {
        'login': user_meta['login'],
        'followers': user_meta['followers']['totalCount'],
        'public_repos': user_meta['publicRepos']['totalCount'],
        'stars': total_stars,
        'forks': total_forks,
        'prs': user_meta['pullRequests']['totalCount'],
        'issues': user_meta['issues']['totalCount'],
        'contributions_1y': contrib['contributionCalendar']['totalContributions'],
        'public_commits_1y': contrib['totalCommitContributions'],
        'restricted_1y': contrib['restrictedContributionsCount'],
        'top_langs': top_langs,
        'updated_date': dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%d'),
    }


def fmt_num(n: int) -> str:
    return f'{n:,}'


def render_svg(stats: dict) -> str:
    login = escape(stats['login'])
    updated = escape(stats['updated_date'])

    # 6 spacious stat tiles arranged in a 3x2 grid inside the left column (x=42..474)
    tiles = [
        ('CONTRIBUTIONS', fmt_num(stats['contributions_1y']), '#00C853', '#00E676', 'contrib'),
        ('TOTAL STARS', fmt_num(stats['stars']), '#D97706', '#FFD740', 'star'),
        ('PUBLIC REPOS', fmt_num(stats['public_repos']), '#1468E5', '#37D5FF', 'repo'),
        ('FOLLOWERS', fmt_num(stats['followers']), '#7F52FF', '#A97BFF', 'user'),
        ('PULL REQUESTS', fmt_num(stats['prs']), '#0891B2', '#00E5FF', 'pr'),
        ('ISSUES OPENED', fmt_num(stats['issues']), '#64748B', '#94A3B8', 'issue'),
    ]

    tile_w = 136
    tile_h = 56
    gap_x = 12
    gap_y = 12
    tiles_svg = []
    for idx, (label, value, color_light, color_dark, kind) in enumerate(tiles):
        col = idx % 3
        row = idx // 3
        tx = col * (tile_w + gap_x)
        ty = row * (tile_h + gap_y)
        tiles_svg.append(
            f'''      <g transform="translate({tx}, {ty})">
        <rect x="0" y="0" width="{tile_w}" height="{tile_h}" rx="10" class="stat-tile" />
        <circle cx="14" cy="18" r="3.5" class="accent-{kind}" />
        <text x="23" y="21" class="font-sans stat-label">{escape(label)}</text>
        <text x="12" y="45" class="font-sans stat-value">{escape(value)}</text>
      </g>'''
        )

    # Stacked language progress bar (x=0..256, y=0, h=10)
    bar_w = 256.0
    top_langs = stats['top_langs']
    bar_total_pct = sum(pct for _, _, pct in top_langs) or 1.0
    cur_x = 0.0
    bar_segments = []
    for name, color, pct in top_langs:
        seg_w = max(2.0, bar_w * (pct / bar_total_pct))
        if cur_x + seg_w > bar_w:
            seg_w = bar_w - cur_x
        bar_segments.append(
            f'          <rect x="{cur_x:.2f}" y="0" width="{seg_w:.2f}" height="10" fill="{escape(color)}" />'
        )
        cur_x += seg_w

    # 2-column language legend (6 items -> 3 rows x 2 cols)
    legend_svg = []
    for idx, (name, color, pct) in enumerate(top_langs):
        col = idx % 2
        row = idx // 2
        lx = col * 134
        ly = row * 24
        legend_svg.append(
            f'''        <g transform="translate({lx}, {ly})">
          <circle cx="5" cy="-3.5" r="4" fill="{escape(color)}" />
          <text x="15" y="0" class="font-sans lang-name">{escape(name)}</text>
          <text x="122" y="0" class="font-mono lang-pct" text-anchor="end">{pct:.1f}%</text>
        </g>'''
        )

    accent_light_css = '\n'.join(
        f'    .accent-{kind} {{ fill: {cl}; }}' for _, _, cl, _, kind in tiles
    )
    accent_dark_css = '\n'.join(
        f'      .accent-{kind} {{ fill: {cd}; }}' for _, _, _, cd, kind in tiles
    )

    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 220" width="100%" height="220" role="img" aria-label="{login} GitHub Statistics">
  <title>{login} GitHub Statistics</title>
  <defs>
    <linearGradient id="statsTitleGradLight" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#0f172a" />
      <stop offset="55%" stop-color="#4338ca" />
      <stop offset="100%" stop-color="#0891b2" />
    </linearGradient>
    <linearGradient id="statsTitleGradDark" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#00E5FF" />
      <stop offset="50%" stop-color="#7F52FF" />
      <stop offset="100%" stop-color="#00E676" />
    </linearGradient>
    <clipPath id="langBarClip">
      <rect x="0" y="0" width="256" height="10" rx="5" />
    </clipPath>
    <filter id="shadow-stats" x="-5%" y="-10%" width="110%" height="125%">
      <feDropShadow dx="0" dy="6" stdDeviation="6" flood-opacity="0.08" flood-color="#000" />
    </filter>
  </defs>

  <style>
    .font-sans {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
    }}
    .font-mono {{
      font-family: ui-monospace, SFMono-Regular, SF Mono, Menlo, Monaco, Consolas, monospace;
    }}

    /* Light Theme (Default) */
    .card-bg {{ fill: #ffffff; stroke: #e1e4e8; stroke-width: 1; }}
    .eyebrow {{ fill: #7F52FF; font-weight: 700; font-size: 10.5px; letter-spacing: 1.8px; }}
    .title {{ fill: url(#statsTitleGradLight); font-weight: 800; font-size: 18px; }}
    .stat-tile {{ fill: #f6f8fa; stroke: #e1e4e8; stroke-width: 1; }}
    .stat-label {{ fill: #57606a; font-weight: 700; font-size: 8.5px; letter-spacing: 0.7px; }}
    .stat-value {{ fill: #0f172a; font-weight: 800; font-size: 19px; }}
    .divider {{ stroke: #e1e4e8; stroke-width: 1; }}
    .panel-heading {{ fill: #0f172a; font-weight: 700; font-size: 12px; }}
    .bar-track {{ fill: #eaeef2; }}
    .lang-name {{ fill: #24292f; font-weight: 600; font-size: 11px; }}
    .lang-pct {{ fill: #57606a; font-size: 10px; }}
    .footer {{ fill: #6e7781; font-size: 9.5px; }}
{accent_light_css}

    /* Dark Theme Overrides */
    @media (prefers-color-scheme: dark) {{
      .card-bg {{ fill: #0d1117; stroke: #30363d; }}
      .eyebrow {{ fill: #c4b5fd; }}
      .title {{ fill: url(#statsTitleGradDark); }}
      .stat-tile {{ fill: #161b22; stroke: #30363d; }}
      .stat-label {{ fill: #8b949e; }}
      .stat-value {{ fill: #f0f6fc; }}
      .divider {{ stroke: #21262d; }}
      .panel-heading {{ fill: #f0f6fc; }}
      .bar-track {{ fill: #21262d; }}
      .lang-name {{ fill: #c9d1d9; }}
      .lang-pct {{ fill: #8b949e; }}
      .footer {{ fill: #6e7781; }}
{accent_dark_css}
    }}
  </style>

  <!-- Background Card -->
  <rect x="2" y="2" width="796" height="216" rx="16" class="card-bg" filter="url(#shadow-stats)" />

  <!-- Header Row -->
  <g transform="translate(42, 34)">
    <text x="0" y="0" class="font-sans eyebrow">GITHUB ACTIVITY · @{login}</text>
    <text x="728" y="0" class="font-mono footer" text-anchor="end">Updated {updated}</text>
  </g>

  <!-- Left Column: 3x2 Metrics Grid -->
  <g transform="translate(42, 54)">
{chr(10).join(tiles_svg)}
  </g>

  <!-- Vertical Column Separator -->
  <line x1="496" y1="54" x2="496" y2="178" class="divider" />

  <!-- Right Column: Top Languages -->
  <g transform="translate(514, 62)">
    <text x="0" y="0" class="font-sans panel-heading">Top Languages</text>
    <text x="256" y="0" class="font-mono footer" text-anchor="end">Public repos</text>

    <!-- Stacked Language Bar -->
    <g transform="translate(0, 14)">
      <rect x="0" y="0" width="256" height="10" rx="5" class="bar-track" />
      <g clip-path="url(#langBarClip)">
{chr(10).join(bar_segments)}
      </g>
    </g>

    <!-- 2-Column Legend -->
    <g transform="translate(0, 52)">
{chr(10).join(legend_svg)}
    </g>
  </g>

  <!-- Footer -->
  <text x="42" y="200" class="font-mono footer">Contributions cover the last 12 months · Self-hosted SVG refreshed daily via GitHub Actions</text>
</svg>
'''


def sync_readme_public_repos(public_repos: int) -> None:
    if not os.path.exists(README_PATH):
        return
    with open(README_PATH, 'r', encoding='utf-8') as f:
        content = f.read()
    updated = re.sub(
        r'(Public_Repos-)\d+(-2C8EBB)',
        rf'\g<1>{public_repos}\g<2>',
        content,
    )
    if updated != content:
        with open(README_PATH, 'w', encoding='utf-8') as f:
            f.write(updated)


def read_previous_contributions() -> int | None:
    if not os.path.exists(OUTPUT_SVG):
        return None
    with open(OUTPUT_SVG, 'r', encoding='utf-8') as f:
        svg = f.read()
    match = re.search(
        r'>CONTRIBUTIONS</text>\s*<text[^>]*class="[^"]*stat-value[^"]*"[^>]*>([\d,]+)</text>',
        svg,
    )
    if not match:
        return None
    return int(match.group(1).replace(',', ''))


def main() -> int:
    token = os.environ.get('GITHUB_TOKEN') or os.environ.get('GH_TOKEN')
    if not token:
        print('ERROR: GITHUB_TOKEN is not set.', file=sys.stderr)
        return 1

    stats = fetch_stats(token, USERNAME)

    has_stats_token = os.environ.get('HAS_STATS_TOKEN', 'true').lower() == 'true'
    prev_contrib = read_previous_contributions()
    if (
        not has_stats_token
        and stats['restricted_1y'] == 0
        and prev_contrib is not None
        and prev_contrib > stats['contributions_1y']
    ):
        print(
            f"NOTE: STATS_TOKEN not set; preserving previous CONTRIBUTIONS total "
            f"({prev_contrib:,} vs public-only {stats['contributions_1y']:,}). "
            f"Add a read-only STATS_TOKEN secret to keep private contributions updated daily."
        )
        stats['contributions_1y'] = prev_contrib

    svg = render_svg(stats)

    os.makedirs(os.path.dirname(OUTPUT_SVG), exist_ok=True)
    with open(OUTPUT_SVG, 'w', encoding='utf-8') as f:
        f.write(svg)

    sync_readme_public_repos(stats['public_repos'])
    print(
        f"Generated {OUTPUT_SVG} for @{stats['login']} "
        f"(contrib_1y={stats['contributions_1y']}, stars={stats['stars']}, "
        f"repos={stats['public_repos']}, followers={stats['followers']}, "
        f"prs={stats['prs']}, issues={stats['issues']}, updated={stats['updated_date']})"
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
