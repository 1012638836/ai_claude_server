#!/usr/bin/env python3
"""
江苏大学教职工信息爬取 v3 - 正确从链接文本/标题提取姓名
"""

import json
import re
import time
import csv
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urljoin, urlparse

import requests
import urllib3
from bs4 import BeautifulSoup
import anthropic

urllib3.disable_warnings()

client = anthropic.Anthropic()

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
                  'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
}

# ─── 工具函数 ─────────────────────────────────────────────────────────────────

def fetch_html(url: str, timeout: int = 15) -> str:
    try:
        resp = requests.get(url, headers=HEADERS, timeout=timeout, verify=False)
        resp.encoding = resp.apparent_encoding
        return resp.text
    except:
        return ''

def fetch_soup(url: str) -> BeautifulSoup:
    return BeautifulSoup(fetch_html(url), 'html.parser')

def call_llm(prompt: str, max_tokens: int = 10) -> str:
    msg = client.messages.create(
        model='claude-haiku-4-5-20251001',
        max_tokens=max_tokens,
        messages=[{'role': 'user', 'content': prompt}]
    )
    return msg.content[0].text.strip()

# ─── 姓名提取核心函数 ─────────────────────────────────────────────────────────

def extract_name_from_text(text: str) -> str:
    """
    从任意文本中提取中文人名
    例: "丁建宁   教授、博士生导师" → "丁建宁"
    例: "张三-江苏大学" → "张三"
    """
    text = text.strip()
    if not text:
        return ''

    # 提取开头的连续中文字符（2-4个）
    # 匹配以中文字符开头的部分（允许·作为连接符）
    match = re.match(r'^([·\u4e00-\u9fff]{2,4})', text)
    if match:
        candidate = match.group(1)
        if is_valid_chinese_name(candidate):
            return candidate

    # 从标题中用分隔符分割，取第一段
    for sep_pattern in [r'[-—_|]', r'[，,]', r'\s+']:
        parts = re.split(sep_pattern, text, maxsplit=1)
        if parts:
            part = parts[0].strip()
            inner = re.match(r'^([·\u4e00-\u9fff]{2,4})', part)
            if inner:
                candidate = inner.group(1)
                if is_valid_chinese_name(candidate):
                    return candidate

    return ''

BAD_NAME_WORDS = {
    '师资', '队伍', '新闻', '中心', '学院', '大学', '研究', '管理', '信息',
    '首页', '导航', '联系', '更多', '人才', '引进', '通知', '公告', '党委',
    '动态', '风采', '简历', '职称', '部门', '教研', '实验', '主任', '书记',
    '院长', '副院', '行政', '就业', '招生', '概况', '简介', '教学', '学生',
    '工作', '系统', '提示', '错误', '警告', '暂无', '更多', '查看',
}

def is_valid_chinese_name(name: str) -> bool:
    """验证是否为有效中文人名（2-4字）"""
    if not name:
        return False
    cleaned = name.replace('·', '')
    if not (2 <= len(cleaned) <= 4):
        return False
    for c in cleaned:
        if not ('\u4e00' <= c <= '\u9fff'):
            return False
    for bad in BAD_NAME_WORDS:
        if bad in name:
            return False
    return True

# ─── URL判断 ──────────────────────────────────────────────────────────────────

COMMON_PINYIN_SURNAMES = {
    'zhang', 'wang', 'li', 'zhao', 'qian', 'sun', 'zhou', 'wu', 'zheng',
    'feng', 'chen', 'wei', 'jiang', 'shen', 'han', 'yang', 'zhu', 'qin',
    'xu', 'he', 'lv', 'shi', 'kong', 'cao', 'yan', 'jin', 'tao', 'qi',
    'xie', 'zou', 'yu', 'bai', 'dou', 'su', 'pan', 'ge', 'fan', 'peng',
    'lu', 'guo', 'liu', 'lin', 'hu', 'luo', 'gao', 'xia', 'cai', 'tian',
    'du', 'tang', 'ding', 'xue', 'lei', 'zeng', 'liao', 'ye', 'long',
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

# ─── 从列表页收集 (name, url) ─────────────────────────────────────────────────

def collect_teacher_pairs(szdw_url: str, college_name: str) -> list:
    """
    从师资队伍页（含翻页）收集 {url: name} 字典
    返回 [(name, url), ...]
    """
    visited = set()
    url_to_name = {}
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
                link_text = a.get_text(strip=True)
                # 尝试从链接文本提取姓名
                name_from_text = extract_name_from_text(link_text) if link_text else ''
                # 只保存有名字的或未记录的
                if full not in url_to_name:
                    url_to_name[full] = name_from_text
                elif not url_to_name[full] and name_from_text:
                    url_to_name[full] = name_from_text

        next_url = find_next_page_url(soup, current_url)
        if next_url and next_url not in visited:
            current_url = next_url
            page += 1
            time.sleep(0.3)
        else:
            break

    print(f'  [{college_name}] Found {len(url_to_name)} teacher URLs')
    return [(name, url) for url, name in url_to_name.items()]

# ─── 抓取详情页 ───────────────────────────────────────────────────────────────

def extract_content(soup: BeautifulSoup) -> str:
    for tag in soup(['script', 'style', 'noscript', 'nav', 'header', 'footer']):
        tag.decompose()
    NAV_KW = ['首页', '导航', '返回', '学院概况', '师资队伍', '党群工作']
    best_el, best_len = None, 0
    for el in soup.find_all(['div', 'article', 'section', 'main', 'td']):
        text = el.get_text(strip=True)
        if len(text) < 50:
            continue
        if sum(1 for kw in NAV_KW if kw in text) >= 3:
            continue
        if len(text) > best_len:
            best_len = len(text)
            best_el = el
    if best_el:
        return re.sub(r'\n{3,}', '\n\n', best_el.get_text(separator='\n', strip=True))[:5000]
    return soup.get_text(separator='\n', strip=True)[:5000]

def scrape_teacher_detail(name: str, url: str) -> dict:
    result = {'name': name, 'content': '', 'url': url}
    try:
        html = fetch_html(url)
        if not html:
            return result
        soup = BeautifulSoup(html, 'html.parser')

        # 如果还没有姓名，从页面提取
        if not name:
            # 从title提取
            title_tag = soup.find('title')
            if title_tag:
                title_text = title_tag.get_text(strip=True)
                # title格式通常: "姓名  职称-学院名"
                name = extract_name_from_text(title_text)
            # 从h1-h4提取（如果title失败）
            if not name:
                for tag in ['h1', 'h2', 'h3', 'h4']:
                    for el in soup.find_all(tag):
                        t = el.get_text(strip=True)
                        n = extract_name_from_text(t)
                        if n:
                            name = n
                            break
                    if name:
                        break
            result['name'] = name

        result['content'] = extract_content(soup)
    except:
        pass
    return result

# ─── 学院列表获取 ─────────────────────────────────────────────────────────────

JUDGE_PROMPT = """
给你一个json结构的数据：{{"title": "网站名称", "content": "网站抓取下来的内容"}}
请你判断该网站是否是一个学院官网。注意党群机关，内设处室，学生之家，研究生院，信息公开，教职工入口，附属单位都不是学院。
学院、研究院、实验室、研究中心、研究所算作学院。
最后你返回的是0或者1，1:该网站是学院官网，0:该网站不是学院官网，只返回0或者1。
json结构的数据：{url_content}
"""

def fetch_page_text(url: str, max_len: int = 5000) -> str:
    try:
        soup = fetch_soup(url)
        for tag in soup(['script', 'style', 'noscript']):
            tag.decompose()
        text = '\n'.join(
            re.sub(r'\s+', ' ', line).strip()
            for line in soup.get_text(separator='\n').splitlines()
            if line.strip()
        )
        return text[:max_len]
    except:
        return ''

def judge_one(index, title, url):
    content = fetch_page_text(url)
    payload = json.dumps({'title': title, 'content': content}, ensure_ascii=False)
    prompt = JUDGE_PROMPT.format(url_content=payload)
    try:
        result = call_llm(prompt, max_tokens=10)
        val = int(result.strip()[0]) if result.strip() else 0
        return index, val
    except:
        return index, 0

def school_judge_main(links, max_workers=5):
    results = [None] * len(links)
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = {ex.submit(judge_one, i, t, u): i for i, (t, u) in enumerate(links)}
        for fut in as_completed(futures):
            idx, val = fut.result()
            results[idx] = val
    return [links[i] for i, v in enumerate(results) if v == 1]

def get_all_links_naive(target_url):
    html = fetch_html(target_url)
    soup = BeautifulSoup(html, 'html.parser')
    base_domain = urlparse(target_url).netloc
    main_domain = '.'.join(base_domain.split('.')[-2:])
    STATIC_EXTS = {'.jpg', '.jpeg', '.png', '.gif', '.bmp', '.svg', '.webp',
                   '.css', '.js', '.pdf', '.ico'}
    seen, links = set(), []
    for a in soup.find_all('a', href=True):
        href = a['href'].strip()
        if not href or href.startswith('#') or href.startswith('javascript:'):
            continue
        full = urljoin(target_url, href)
        parsed = urlparse(full)
        if not (parsed.netloc == base_domain or parsed.netloc.endswith('.' + main_domain)):
            continue
        if any(parsed.path.lower().endswith(e) for e in STATIC_EXTS):
            continue
        if full not in seen:
            title = a.get_text(strip=True) or href
            links.append([title, full])
            seen.add(full)
    return links

def get_szdw_main(base_url):
    try:
        html = fetch_html(base_url)
        soup = BeautifulSoup(html, 'html.parser')
        TEACHER_TEXT_KW = ['师资队伍', '师资概况', '师资', '教师队伍', '教师', '全体教师']
        TEACHER_URL_PAT = ['szdw', 'teacher', 'faculty', 'staff', '师资']
        SKIP_EXTS = ['.jpg', '.jpeg', '.png', '.gif', '.css', '.js', '.pdf']
        found = []
        for a in soup.find_all('a', href=True):
            text = a.get_text(strip=True)
            href = a['href']
            text_match = any(kw in text for kw in TEACHER_TEXT_KW)
            url_match = any(pat in href.lower() for pat in TEACHER_URL_PAT)
            if not (text_match or url_match):
                continue
            full = urljoin(base_url, href)
            if urlparse(full).netloc != urlparse(base_url).netloc:
                continue
            if any(e in href.lower() for e in SKIP_EXTS):
                continue
            priority = 3 if '师资队伍' in text else (2 if '师资' in text else 1)
            found.append((priority, text, full))
        if not found:
            return ''
        found.sort(key=lambda x: x[0], reverse=True)
        best_priority, best_url = found[0][0], found[0][2]
        for p, text, url in found:
            if p == best_priority:
                if '概况' in text:
                    return url
                if 'list' in url.lower() or 'szgk' in url.lower():
                    best_url = url
        return best_url
    except:
        return ''

COLLEGE_KEYWORDS = ['学院', '系', '实验室', '研究院', '研究中心', '研究所', '中心']

def get_school_szdw_main(jgsz_url):
    all_links = get_all_links_naive(jgsz_url)
    print(f'[school_judge] Judging {len(all_links)} links...')
    college_links = school_judge_main(all_links)
    print(f'[school_judge] Found {len(college_links)} colleges')
    result = []
    for title, url in college_links:
        try:
            if not any(kw in title for kw in COLLEGE_KEYWORDS):
                continue
            szdw_url = get_szdw_main(url)
            if szdw_url:
                result.append([title, szdw_url])
                print(f'  ✓ {title}: {szdw_url}')
            else:
                print(f'  ✗ {title}: no szdw found')
        except:
            print(traceback.format_exc())
    return result

# ─── 爬取单个学院 ─────────────────────────────────────────────────────────────

def scrape_college(college_name: str, szdw_url: str) -> list:
    print(f'\n{"="*60}')
    print(f'学院: {college_name}')

    pairs = collect_teacher_pairs(szdw_url, college_name)
    if not pairs:
        print(f'  [{college_name}] No teacher URLs found!')
        return []

    print(f'  [{college_name}] Scraping {len(pairs)} pages...')

    records = []
    with ThreadPoolExecutor(max_workers=3) as ex:
        futures = {ex.submit(scrape_teacher_detail, name, url): (name, url)
                   for name, url in pairs}
        for fut in as_completed(futures):
            d = fut.result()
            # 最终姓名验证
            final_name = d['name']
            if is_valid_chinese_name(final_name):
                records.append([college_name, final_name, d['url'], d['content']])

    print(f'  [{college_name}] Valid records: {len(records)}')
    return records

# ─── 主函数 ───────────────────────────────────────────────────────────────────

def main():
    jgsz_url = 'https://www.ujs.edu.cn/jgsz.htm'
    output_file = '江苏大学.csv'

    print('=' * 70)
    print('江苏大学教职工信息爬取 v3')
    print('=' * 70)

    print('\n[Step 1] 获取学院师资队伍页列表...')
    college_szdw_list = get_school_szdw_main(jgsz_url)
    print(f'\n找到 {len(college_szdw_list)} 个学院')

    print('\n[Step 2] 爬取各学院教师信息...')
    all_records = []
    for college_name, szdw_url in college_szdw_list:
        try:
            records = scrape_college(college_name, szdw_url)
            all_records.extend(records)
        except Exception:
            print(traceback.format_exc())

    print(f'\n共获取 {len(all_records)} 条有效记录')

    if len(all_records) < 200:
        print(f'\n[WARNING] 记录数 {len(all_records)} < 200，重新爬取...')
        seen_urls = {r[2] for r in all_records}
        retry = []
        for college_name, szdw_url in college_szdw_list:
            try:
                for rec in scrape_college(college_name, szdw_url):
                    if rec[2] not in seen_urls:
                        retry.append(rec)
                        seen_urls.add(rec[2])
            except:
                pass
        all_records.extend(retry)

    with open(output_file, 'w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['学院名', '教师名', '个人主页url', '个人主页内容'])
        writer.writerows(all_records)

    print(f'\n✓ 完成！共 {len(all_records)} 条写入 {output_file}')

    from collections import Counter
    counts = Counter(r[0] for r in all_records)
    print('\n各学院教师数统计:')
    for c, n in sorted(counts.items(), key=lambda x: -x[1]):
        print(f'  {c[:35]:<35} {n}')

if __name__ == '__main__':
    main()
