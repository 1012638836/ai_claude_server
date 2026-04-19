#!/usr/bin/env python3
"""
江苏大学教职工信息爬取 v2 - 从列表页链接文本获取姓名（更可靠）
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
    except Exception as e:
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

# ─── 姓名验证（严格版）────────────────────────────────────────────────────────

# 常见页面标题/菜单词汇，排除掉
BAD_NAME_WORDS = {
    '师资', '队伍', '新闻', '中心', '学院', '大学', '研究', '管理', '信息',
    '首页', '导航', '联系', '更多', '人才', '引进', '通知', '公告', '党委',
    '学工', '动态', '风采', '简历', '职称', '部门', '评审', '系主任', '教研',
    '实验', '主任', '书记', '院长', '副院', '处长', '科长', '教员', '行政',
    '就业', '招生', '招聘', '毕业', '学生', '工作', '概况', '简介', '教学',
}

def is_valid_chinese_name(name: str) -> bool:
    """验证是否为有效中文人名（2-4字）"""
    name = name.strip()
    if not name:
        return False
    # 处理少数民族名（含·）
    cleaned = name.replace('·', '')
    # 长度检查
    if not (2 <= len(cleaned) <= 4):
        return False
    # 必须全是中文
    for c in cleaned:
        if not ('\u4e00' <= c <= '\u9fff'):
            return False
    # 排除常见非人名词汇
    for bad in BAD_NAME_WORDS:
        if bad in name:
            return False
    return True

# ─── 从列表页提取 (name, url) 对 ──────────────────────────────────────────────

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

def collect_teacher_name_url_pairs(szdw_url: str, college_name: str) -> list:
    """
    从师资队伍页（含翻页）收集 (name, url) 对
    优先从链接文本获取姓名
    返回 [(name, url), ...]
    """
    visited = set()
    pairs = {}  # url -> name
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

            # 尝试从链接文本获取姓名
            link_text = a.get_text(strip=True)

            # 如果链接文本是有效姓名，记录
            if is_valid_chinese_name(link_text) and url_looks_like_teacher(full):
                pairs[full] = link_text
            # 如果URL看起来是教师页但文本不是姓名，先记录URL，名字后面从详情页提取
            elif url_looks_like_teacher(full) and full not in pairs:
                pairs[full] = ''

        next_url = find_next_page_url(soup, current_url)
        if next_url and next_url not in visited:
            current_url = next_url
            page += 1
            time.sleep(0.3)
        else:
            break

    print(f'  [{college_name}] Found {len(pairs)} teacher URLs')
    return list(pairs.items())

# ─── 从详情页提取内容和姓名（备用）────────────────────────────────────────────

INVALID_CONTENT_PATTERNS = [
    '您没有访问当前栏目的权限',
    'VPN地址',
    '校内用户',
]

def is_valid_content(content: str) -> bool:
    for pattern in INVALID_CONTENT_PATTERNS:
        if pattern in content:
            return False
    return len(content.strip()) >= 50

def extract_name_from_detail_page(soup: BeautifulSoup) -> str:
    """从详情页提取教师姓名（备用）"""
    # 策略1: 找"姓名："后面的内容
    text = soup.get_text()
    match = re.search(r'姓\s*名[：:]\s*([^\s\n]{2,4})', text)
    if match:
        name = match.group(1).strip()
        if is_valid_chinese_name(name):
            return name

    # 策略2: 找 h1/h2 里的短中文文本
    for tag in ['h1', 'h2', 'h3']:
        for el in soup.find_all(tag):
            t = el.get_text(strip=True)
            if is_valid_chinese_name(t):
                return t

    # 策略3: title 中用分隔符提取
    title_tag = soup.find('title')
    if title_tag:
        for part in re.split(r'[-—_|，,]', title_tag.get_text(strip=True)):
            part = part.strip()
            if is_valid_chinese_name(part):
                return part

    return ''

def extract_content(soup: BeautifulSoup) -> str:
    """提取页面主要内容"""
    for tag in soup(['script', 'style', 'noscript', 'nav', 'header', 'footer']):
        tag.decompose()
    NAV_KW = ['首页', '导航', '返回', '学院概况', '师资队伍', '党群工作']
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

def scrape_teacher_detail(name: str, url: str) -> dict:
    """抓取单个教师详情页"""
    result = {'name': name, 'content': '', 'url': url}
    try:
        html = fetch_html(url)
        if not html:
            return result
        soup = BeautifulSoup(html, 'html.parser')

        # 如果还没有姓名，从详情页提取
        if not name:
            result['name'] = extract_name_from_detail_page(soup)

        result['content'] = extract_content(soup)
    except Exception as e:
        pass
    return result

# ─── 从机构设置页获取学院列表（使用LLM判断）────────────────────────────────────

JUDGE_PROMPT = """
给你一个json结构的数据：{{"title": "网站名称", "content": "网站抓取下来的内容"}}
请你从以上网页数据中判断该网站是否是一个学院官网，你先从网站名称上判断该网站是否是学院官网，例如计算机学院，电子信息学院，机械工程学院，能源动力学院等等，都是学院官网。
除此之外，全国重点实验室，各个研究方向的研究院，创新中心以及研究所也算作学院，也要判断为该网站是学院官网。
注意党群机关，内设处室，学生之家，研究生院，信息公开党务公开网站，教师主页，教职工入口网站，学子在线以及其他附属直属单位都不是学院。
如果你从网站名称中不能判断该网站是否是学院网站，那就从网站爬取下来的内容进行判断。
最后你返回的是0或者1，1:该网站是学院官网，0:该网站不是学院官网，注意你只可以返回0或者1，千万不要返回其他内容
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

def judge_one(index: int, title: str, url: str) -> tuple:
    content = fetch_page_text(url)
    payload = json.dumps({'title': title, 'content': content}, ensure_ascii=False)
    prompt = JUDGE_PROMPT.format(url_content=payload)
    try:
        result = call_llm(prompt, max_tokens=10)
        val = int(result.strip()[0]) if result.strip() else 0
        return index, val
    except:
        return index, 0

def school_judge_main(links: list, max_workers: int = 5) -> list:
    results = [None] * len(links)
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = {ex.submit(judge_one, i, t, u): i for i, (t, u) in enumerate(links)}
        for fut in as_completed(futures):
            idx, val = fut.result()
            results[idx] = val
    return [links[i] for i, v in enumerate(results) if v == 1]

def get_all_links_naive(target_url: str) -> list:
    html = fetch_html(target_url)
    soup = BeautifulSoup(html, 'html.parser')
    base_domain = urlparse(target_url).netloc
    domain_parts = base_domain.split('.')
    main_domain = '.'.join(domain_parts[-2:]) if len(domain_parts) >= 2 else base_domain
    STATIC_EXTS = {'.jpg', '.jpeg', '.png', '.gif', '.bmp', '.svg', '.webp',
                   '.css', '.js', '.pdf', '.ico'}
    seen, links = set(), []
    for a in soup.find_all('a', href=True):
        href = a['href'].strip()
        if not href or href.startswith('#') or href.startswith('javascript:'):
            continue
        full_url = urljoin(target_url, href)
        parsed = urlparse(full_url)
        if not (parsed.netloc == base_domain or parsed.netloc.endswith('.' + main_domain)):
            continue
        if any(parsed.path.lower().endswith(ext) for ext in STATIC_EXTS):
            continue
        if full_url not in seen:
            title = a.get_text(strip=True) or href
            links.append([title, full_url])
            seen.add(full_url)
    return links

def get_szdw_main(base_url: str) -> str:
    try:
        html = fetch_html(base_url)
        soup = BeautifulSoup(html, 'html.parser')
        TEACHER_TEXT_KW = ['师资队伍', '师资概况', '师资', '教师队伍', '教师', '全体教师', '专任教师']
        TEACHER_URL_PAT = ['szdw', 'teacher', 'faculty', 'staff', '师资']
        SKIP_EXTS = ['.jpg', '.jpeg', '.png', '.gif', '.bmp', '.svg', '.css', '.js', '.pdf']
        found = []
        for a in soup.find_all('a', href=True):
            text = a.get_text(strip=True)
            href = a['href']
            href_lower = href.lower()
            text_match = any(kw in text for kw in TEACHER_TEXT_KW)
            url_match = any(pat in href_lower for pat in TEACHER_URL_PAT)
            if not (text_match or url_match):
                continue
            full_url = urljoin(base_url, href)
            if urlparse(full_url).netloc != urlparse(base_url).netloc:
                continue
            if any(ext in href_lower for ext in SKIP_EXTS):
                continue
            priority = 3 if '师资队伍' in text else (2 if '师资' in text else 1)
            found.append((priority, text, full_url))
        if not found:
            return ''
        found.sort(key=lambda x: x[0], reverse=True)
        best_priority = found[0][0]
        best_url = found[0][2]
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
EXCLUDE_TITLES = {'招生', '院系部门', '学院总览'}

def get_school_szdw_main(jgsz_url: str) -> list:
    all_links = get_all_links_naive(jgsz_url)
    print(f'[school_judge] Judging {len(all_links)} links...')
    college_links = school_judge_main(all_links)
    print(f'[school_judge] Found {len(college_links)} colleges')
    result = []
    for title, url in college_links:
        try:
            if not any(kw in title for kw in COLLEGE_KEYWORDS):
                continue
            if title in EXCLUDE_TITLES:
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
    """
    爬取单个学院，返回 [[college, name, url, content], ...]
    """
    print(f'\n{"="*60}')
    print(f'学院: {college_name}')

    # 获取 (name, url) 对
    name_url_pairs = collect_teacher_name_url_pairs(szdw_url, college_name)
    if not name_url_pairs:
        print(f'  [{college_name}] No teacher URLs found!')
        return []

    print(f'  [{college_name}] Scraping {len(name_url_pairs)} pages...')

    records = []
    with ThreadPoolExecutor(max_workers=3) as ex:
        futures = {ex.submit(scrape_teacher_detail, name, url): (name, url)
                   for name, url in name_url_pairs}
        for fut in as_completed(futures):
            d = fut.result()
            # 只保留有效内容 + 有效姓名
            if is_valid_content(d['content']) and is_valid_chinese_name(d['name']):
                records.append([college_name, d['name'], d['url'], d['content']])

    print(f'  [{college_name}] Valid records: {len(records)}')
    return records

# ─── 主函数 ───────────────────────────────────────────────────────────────────

def main():
    jgsz_url = 'https://www.ujs.edu.cn/jgsz.htm'
    output_file = '江苏大学.csv'

    print('=' * 70)
    print('江苏大学教职工信息爬取 v2')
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

    # 检查数量
    if len(all_records) < 200:
        print(f'\n[WARNING] 记录数 {len(all_records)} < 200，重新爬取...')
        retry = []
        seen_urls = {r[2] for r in all_records}
        for college_name, szdw_url in college_szdw_list:
            try:
                for rec in scrape_college(college_name, szdw_url):
                    if rec[2] not in seen_urls:
                        retry.append(rec)
                        seen_urls.add(rec[2])
            except:
                pass
        all_records.extend(retry)
        print(f'重爬后共 {len(all_records)} 条')

    # 写入CSV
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
