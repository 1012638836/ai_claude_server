#!/usr/bin/env python3
"""
清洗已有数据并补爬数量不足的学院
"""
import csv
import re
import time
import traceback
from urllib.parse import urljoin, urlparse
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
import urllib3
from bs4 import BeautifulSoup

urllib3.disable_warnings()

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
                  'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
}

# ─── 无效内容关键词 ────────────────────────────────────────────────────────────

INVALID_CONTENT_PATTERNS = [
    '您没有访问当前栏目的权限',
    'VPN地址',
    '校内用户',
    '404',
    'Page Not Found',
    '页面不存在',
]

INVALID_NAMES = {
    '系统提示', '联系我们', '首页', '更多', '下一页', '上一页',
    '返回', '详情', '查看', '暂无', '加载中', '错误提示',
    '温馨提示', '友情链接', '导航', '菜单',
}

# ─── 更严格的姓名验证 ─────────────────────────────────────────────────────────

def is_valid_teacher_name(name: str) -> bool:
    """严格验证教师姓名"""
    name = name.strip()
    if not name:
        return False
    # 长度：2-4字（中文名）
    if not (2 <= len(name) <= 4):
        return False
    # 排除已知无效名
    if name in INVALID_NAMES:
        return False
    # 必须是中文字符（允许·）
    cleaned = name.replace('·', '')
    chinese = sum(1 for c in cleaned if '\u4e00' <= c <= '\u9fff')
    if chinese < 2:  # 至少2个汉字
        return False
    # 不能包含非中文非·字符
    for c in cleaned:
        if not ('\u4e00' <= c <= '\u9fff'):
            return False
    return True

def is_valid_content(content: str) -> bool:
    """检查页面内容是否有效（非错误页面）"""
    for pattern in INVALID_CONTENT_PATTERNS:
        if pattern in content:
            return False
    if len(content.strip()) < 50:
        return False
    return True

# ─── 重新爬取函数（复用scrape_ujs.py的逻辑）────────────────────────────────────

def fetch_html(url: str) -> str:
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15, verify=False)
        resp.encoding = resp.apparent_encoding
        return resp.text
    except:
        return ''

def fetch_soup(url: str) -> BeautifulSoup:
    return BeautifulSoup(fetch_html(url), 'html.parser')

COMMON_PINYIN_SURNAMES = {
    'zhang', 'wang', 'li', 'zhao', 'qian', 'sun', 'zhou', 'wu', 'zheng',
    'feng', 'chen', 'wei', 'jiang', 'shen', 'han', 'yang', 'zhu', 'qin',
    'xu', 'he', 'lv', 'shi', 'kong', 'cao', 'yan', 'jin', 'tao', 'qi',
    'xie', 'zou', 'yu', 'bai', 'dou', 'su', 'pan', 'ge', 'fan', 'peng',
    'lu', 'guo', 'liu', 'lin', 'hu', 'luo', 'gao', 'xia', 'cai', 'tian',
    'du', 'tang', 'ding', 'xue', 'lei', 'he', 'zeng', 'liao', 'ye', 'long',
    'deng', 'cui', 'kang', 'mao', 'jia', 'fu', 'ma', 'cheng', 'dai', 'tan',
    'song', 'meng', 'hou', 'gu', 'liang', 'pang', 'xiong', 'jing', 'duan',
    'shao', 'ruan', 'lan', 'dong', 'qiao', 'bo', 'yue', 'ren', 'yuan',
}

def url_looks_like_teacher(url: str) -> bool:
    path = urlparse(url).path
    segments = [s for s in path.split('/') if s]
    digit_segs = sum(1 for s in segments if any(c.isdigit() for c in s))
    if digit_segs >= 2:
        return True
    last_seg = re.sub(r'\.\w+$', '', segments[-1].lower()) if segments else ''
    if len(last_seg) >= 4:
        for surname in sorted(COMMON_PINYIN_SURNAMES, key=len, reverse=True):
            if last_seg.startswith(surname) and len(last_seg) > len(surname) + 1:
                return True
    return False

def find_next_page_url(soup: BeautifulSoup, current_url: str) -> str:
    NEXT_TEXTS = ['下一页', '下页', '后一页', 'next page', 'next', '»', '›', '>']
    base_domain = urlparse(current_url).netloc
    for a in soup.find_all('a', rel=True):
        if 'next' in (a.get('rel') or []):
            href = a.get('href', '').strip()
            if href and not href.startswith('javascript:'):
                return urljoin(current_url, href)
    for a in soup.find_all('a', href=True):
        text = a.get_text(strip=True)
        href = a['href'].strip()
        if not href or href.startswith('javascript:') or href == '#':
            continue
        for nt in NEXT_TEXTS:
            if text == nt or text.lower() == nt.lower():
                full = urljoin(current_url, href)
                if urlparse(full).netloc == base_domain:
                    return full
    return ''

def extract_teacher_name(soup: BeautifulSoup) -> str:
    for tag in ['h1', 'h2', 'h3', 'h4']:
        for el in soup.find_all(tag):
            text = el.get_text(strip=True)
            if is_valid_teacher_name(text):
                return text
    title_tag = soup.find('title')
    if title_tag:
        for part in re.split(r'[-—_|]', title_tag.get_text(strip=True)):
            part = part.strip()
            if is_valid_teacher_name(part):
                return part
    for cls_kw in ['name', 'teacher', 'title', 'prof', 'js-name']:
        for el in soup.find_all(class_=re.compile(cls_kw, re.I)):
            text = el.get_text(strip=True)
            if is_valid_teacher_name(text):
                return text
    return ''

def extract_content(soup: BeautifulSoup) -> str:
    for tag in soup(['script', 'style', 'noscript', 'nav', 'header', 'footer']):
        tag.decompose()
    NAV_KW = ['首页', '导航', '返回', '学院概况', '师资队伍', '党群工作', '招生信息']
    best_el, best_len = None, 0
    for el in soup.find_all(['div', 'article', 'section', 'main', 'td']):
        text = el.get_text(strip=True)
        if len(text) < 100:
            continue
        if sum(1 for kw in NAV_KW if kw in text) >= 3:
            continue
        if len(text) > best_len:
            best_len = len(text)
            best_el = el
    if best_el:
        return re.sub(r'\n{3,}', '\n\n', best_el.get_text(separator='\n', strip=True))[:5000]
    return soup.get_text(separator='\n', strip=True)[:5000]

def scrape_teacher_detail(url: str) -> dict:
    result = {'name': '', 'content': '', 'url': url}
    try:
        html = fetch_html(url)
        if not html:
            return result
        soup = BeautifulSoup(html, 'html.parser')
        result['name'] = extract_teacher_name(soup)
        result['content'] = extract_content(soup)
    except:
        pass
    return result

def collect_teacher_urls_from_page(szdw_url: str, college_name: str) -> list:
    """从师资队伍页面（含翻页）收集教师URL"""
    visited = set()
    all_urls = set()
    current_url = szdw_url
    page = 1

    while current_url and current_url not in visited:
        visited.add(current_url)
        print(f'  [{college_name}] Page {page}: {current_url}')
        html = fetch_html(current_url)
        if not html:
            break
        soup = BeautifulSoup(html, 'html.parser')
        base_domain = urlparse(current_url).netloc
        SKIP_EXTS = {'.jpg', '.png', '.gif', '.css', '.js', '.pdf', '.svg'}
        for a in soup.find_all('a', href=True):
            href = a['href'].strip()
            if not href or href.startswith('#') or href.startswith('javascript:'):
                continue
            full = urljoin(current_url, href)
            if urlparse(full).netloc != base_domain:
                continue
            if any(urlparse(full).path.lower().endswith(e) for e in SKIP_EXTS):
                continue
            if full == current_url:
                continue
            if url_looks_like_teacher(full):
                all_urls.add(full)
        next_url = find_next_page_url(soup, current_url)
        if next_url and next_url not in visited:
            current_url = next_url
            page += 1
            time.sleep(0.3)
        else:
            break
    return list(all_urls)

def try_find_szdw_url_from_college(college_url: str) -> str:
    """从学院首页找所有可能的师资队伍子页"""
    try:
        soup = fetch_soup(college_url)
        base_domain = urlparse(college_url).netloc
        TEACHER_KW = ['师资队伍', '师资概况', '全体教师', '教师队伍', '所有教师',
                      '专任教师', '教职工', '教师名单', '教工名单']
        found = []
        for a in soup.find_all('a', href=True):
            text = a.get_text(strip=True)
            href = a['href']
            if any(kw in text for kw in TEACHER_KW):
                full = urljoin(college_url, href)
                if urlparse(full).netloc == base_domain:
                    found.append((text, full))
        return found
    except:
        return []

def scrape_college_full(college_name: str, college_homepage: str) -> list:
    """
    尝试从学院主页找到完整的师资队伍页并爬取
    返回 [(college, name, url, content), ...]
    """
    print(f'\n[补爬] {college_name}: {college_homepage}')
    szdw_candidates = try_find_szdw_url_from_college(college_homepage)
    print(f'  找到 {len(szdw_candidates)} 个师资相关链接')

    if not szdw_candidates:
        return []

    all_teacher_urls = set()
    for text, szdw_url in szdw_candidates:
        print(f'  尝试: {text} → {szdw_url}')
        urls = collect_teacher_urls_from_page(szdw_url, college_name)
        all_teacher_urls.update(urls)

    print(f'  共找到 {len(all_teacher_urls)} 个教师URL')
    if not all_teacher_urls:
        return []

    records = []
    with ThreadPoolExecutor(max_workers=3) as ex:
        futures = {ex.submit(scrape_teacher_detail, url): url for url in all_teacher_urls}
        for fut in as_completed(futures):
            d = fut.result()
            if d['name'] and is_valid_teacher_name(d['name']) and is_valid_content(d['content']):
                records.append([college_name, d['name'], d['url'], d['content']])
    return records


# ─── 主流程 ───────────────────────────────────────────────────────────────────

def main():
    input_file = '江苏大学.csv'
    output_file = '江苏大学.csv'

    print('=' * 70)
    print('第一步：清洗现有数据')
    print('=' * 70)

    # 读取现有数据
    rows = []
    with open(input_file, encoding='utf-8-sig') as f:
        reader = csv.reader(f)
        header = next(reader)
        for row in reader:
            rows.append(row)

    print(f'原始记录数: {len(rows)}')

    # 过滤无效记录
    valid_rows = []
    skipped = []
    for row in rows:
        college, name, url, content = row
        if not is_valid_teacher_name(name):
            skipped.append(('invalid_name', name, url))
            continue
        if not is_valid_content(content):
            skipped.append(('invalid_content', name, url))
            continue
        valid_rows.append(row)

    print(f'过滤后有效记录: {len(valid_rows)}')
    print(f'过滤掉记录: {len(skipped)}')

    # 按学院统计
    from collections import Counter
    college_counts = Counter(r[0] for r in valid_rows)
    print('\n各学院有效教师数:')
    for c, cnt in sorted(college_counts.items(), key=lambda x: -x[1]):
        mark = '⚠️' if cnt < 10 else ''
        print(f'  {c[:35]:<35} {cnt} {mark}')

    # 识别数量不足的学院（<10人）并尝试补爬
    print('\n' + '=' * 70)
    print('第二步：对数量不足(<10)的学院进行补爬')
    print('=' * 70)

    # 这些学院的主页URL（从已知信息获取）
    LOW_COUNT_COLLEGES = {
        '数学科学学院': 'https://math.ujs.edu.cn/',
        '电气信息工程学院': 'https://eie.ujs.edu.cn/',
        '食品与生物工程学院': 'https://spswxy.ujs.edu.cn/',
        '生命科学学院': 'https://smkx.ujs.edu.cn/',
        '卓越医师学院、江滨临床医学院（合署）': 'https://zyysxy.ujs.edu.cn/',
        '中国农业装备产业发展研究院、新农村发展研究院（合署）': 'https://aeid.ujs.edu.cn/',
        '，国际基因组学研究中心挂靠': 'https://igc.ujs.edu.cn/',
    }

    extra_records = []
    for college_name, homepage in LOW_COUNT_COLLEGES.items():
        current_count = college_counts.get(college_name, 0)
        if current_count < 10:
            print(f'\n补爬: {college_name} (当前: {current_count}人)')
            try:
                new_records = scrape_college_full(college_name, homepage)
                print(f'  补爬获得 {len(new_records)} 条有效记录')
                extra_records.extend(new_records)
            except Exception:
                print(traceback.format_exc())

    # 合并去重
    all_urls_seen = {r[2] for r in valid_rows}
    for rec in extra_records:
        if rec[2] not in all_urls_seen:
            valid_rows.append(rec)
            all_urls_seen.add(rec[2])

    # 再次验证
    final_rows = [r for r in valid_rows if is_valid_teacher_name(r[1]) and is_valid_content(r[3])]

    print(f'\n最终有效记录数: {len(final_rows)}')

    # 写入CSV
    with open(output_file, 'w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['学院名', '教师名', '个人主页url', '个人主页内容'])
        writer.writerows(final_rows)

    print(f'✓ 已写入 {output_file}')

    # 最终统计
    final_counts = Counter(r[0] for r in final_rows)
    print('\n最终各学院教师数统计:')
    for c, cnt in sorted(final_counts.items(), key=lambda x: -x[1]):
        print(f'  {c[:35]:<35} {cnt}')
    print(f'\n总计: {len(final_rows)} 名教职工，{len(final_counts)} 个学院')

if __name__ == '__main__':
    main()
