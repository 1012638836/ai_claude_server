#!/usr/bin/env python3
"""
江苏大学教职工信息爬取脚本
输出: 江苏大学.csv  (学院名, 教师名, 个人主页url, 个人主页内容)
"""

import json
import re
import time
import csv
import traceback
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urljoin, urlparse

import requests
import urllib3
from bs4 import BeautifulSoup
import anthropic

urllib3.disable_warnings()

client = anthropic.Anthropic()

# ─── 通用工具 ──────────────────────────────────────────────────────────────────

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
                  'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
}

def fetch_html(url: str, timeout: int = 15) -> str:
    """普通 requests 抓取，返回 HTML 字符串"""
    try:
        resp = requests.get(url, headers=HEADERS, timeout=timeout, verify=False)
        resp.encoding = resp.apparent_encoding
        return resp.text
    except Exception as e:
        print(f'[fetch_html] ERROR {url}: {e}')
        return ''

def fetch_soup(url: str) -> BeautifulSoup:
    html = fetch_html(url)
    return BeautifulSoup(html, 'html.parser')

def fetch_page_text(url: str, max_len: int = 8000) -> str:
    """抓取页面纯文本"""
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
    except Exception as e:
        return f'[fetch error: {e}]'

def call_llm(prompt: str, max_tokens: int = 10) -> str:
    msg = client.messages.create(
        model='claude-haiku-4-5-20251001',
        max_tokens=max_tokens,
        messages=[{'role': 'user', 'content': prompt}]
    )
    return msg.content[0].text.strip()

# ─── Step 1: 获取机构设置页所有链接 ───────────────────────────────────────────

def get_all_links_naive(target_url: str) -> list:
    """从机构设置页提取所有链接，返回 [[title, url], ...]"""
    html = fetch_html(target_url)
    # 检查是否遭遇通盾 (页面过短)
    if len(html) < 500:
        print(f'[get_all_links_naive] Page too short ({len(html)} bytes), trying UC driver...')
        html = scrape_with_uc(target_url)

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

    print(f'[get_all_links_naive] Found {len(links)} links on {target_url}')
    return links

# ─── TongDun Bypass ───────────────────────────────────────────────────────────

def scrape_with_uc(url: str) -> str:
    """使用 undetected-chromedriver 绕过通盾"""
    try:
        import undetected_chromedriver as uc
        options = uc.ChromeOptions()
        options.add_argument('--window-size=1280,800')
        options.add_argument('--no-sandbox')
        options.add_argument('--disable-dev-shm-usage')
        driver = uc.Chrome(options=options, headless=False)
        try:
            driver.get(url)
            time.sleep(6)
            source = driver.page_source
            if len(source) < 200:
                raise RuntimeError(f'Challenge not passed. Source: {source[:100]}')
            return source
        finally:
            driver.quit()
    except Exception as e:
        print(f'[scrape_with_uc] ERROR: {e}')
        return ''

# ─── Step 2: LLM 判断是否为学院主页 ──────────────────────────────────────────

JUDGE_PROMPT = """
给你一个json结构的数据：{{"title": "网站名称", "content": "网站抓取下来的内容"}}
请你从以上网页数据中判断该网站是否是一个学院官网，你先从网站名称上判断该网站是否是学院官网，例如计算机学院，电子信息学院，机械工程学院，能源动力学院等等，都是学院官网。
除此之外，全国重点实验室，各个研究方向的研究院，创新中心以及研究所也算作学院，也要判断为该网站是学院官网。
注意党群机关，内设处室，学生之家，研究生院，信息公开党务公开网站，教师主页，教职工入口网站，学子在线以及其他附属直属单位都不是学院。
如果你从网站名称中不能判断该网站是否是学院网站，那就从网站爬取下来的内容进行判断。
最后你返回的是0或者1，1:该网站是学院官网，0:该网站不是学院官网，注意你只可以返回0或者1，千万不要返回其他内容
json结构的数据：{url_content}
"""

def judge_one(index: int, title: str, url: str) -> tuple:
    content = fetch_page_text(url)
    payload = json.dumps({'title': title, 'content': content}, ensure_ascii=False)
    prompt = JUDGE_PROMPT.format(url_content=payload)
    try:
        result = call_llm(prompt, max_tokens=10)
        val = int(result.strip()[0]) if result.strip() else 0
        return index, val
    except Exception:
        return index, 0

def school_judge_main(links: list, max_workers: int = 5) -> list:
    results = [None] * len(links)
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = {ex.submit(judge_one, i, t, u): i for i, (t, u) in enumerate(links)}
        for fut in as_completed(futures):
            idx, val = fut.result()
            results[idx] = val
    return [links[i] for i, v in enumerate(results) if v == 1]

# ─── Step 3: 找学院的师资队伍页 URL ──────────────────────────────────────────

def get_szdw_main(base_url: str) -> str:
    """给定学院主页 URL，找到师资队伍页"""
    try:
        html = fetch_html(base_url)
        if len(html) < 500:
            html = scrape_with_uc(base_url)
        soup = BeautifulSoup(html, 'html.parser')

        TEACHER_TEXT_KW = ['师资队伍', '师资概况', '师资', '教师队伍', '教师']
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
    except Exception as e:
        print(f'[get_szdw_main] ERROR {base_url}: {e}')
        return ''

# ─── 获取所有院系的师资队伍页 ─────────────────────────────────────────────────

COLLEGE_KEYWORDS = ['学院', '系', '实验室', '研究院', '研究中心', '研究所', '中心']
EXCLUDE_TITLES = {'招生', '院系部门', '学院总览'}

def get_school_szdw_main(jgsz_url: str) -> list:
    """返回 [[college_name, szdw_url], ...]"""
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
        except Exception:
            print(traceback.format_exc())

    return result

# ─── 翻页处理 ────────────────────────────────────────────────────────────────

def find_next_page_url(soup: BeautifulSoup, current_url: str) -> str:
    """从页面中找下一页链接"""
    NEXT_TEXTS = ['下一页', '下页', '后一页', 'next page', 'next', '»', '›', '>']
    base_domain = urlparse(current_url).netloc

    # rel="next"
    for a in soup.find_all('a', rel=True):
        if 'next' in (a.get('rel') or []):
            href = a.get('href', '').strip()
            if href and not href.startswith('javascript:'):
                return urljoin(current_url, href)

    # text match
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

# ─── 教师URL启发式判断 ────────────────────────────────────────────────────────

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

# ─── 从师资队伍页抓取教师列表（含翻页）────────────────────────────────────────

def collect_all_teacher_urls(szdw_url: str, college_name: str) -> list:
    """
    遍历师资队伍页（含翻页），收集所有教师详情页URL
    返回 [teacher_url, ...]
    """
    visited_pages = set()
    all_teacher_urls = set()
    current_url = szdw_url
    page_num = 1

    while current_url and current_url not in visited_pages:
        visited_pages.add(current_url)
        print(f'  [{college_name}] Page {page_num}: {current_url}')

        html = fetch_html(current_url)
        if len(html) < 300:
            html = scrape_with_uc(current_url)
        if not html:
            break

        soup = BeautifulSoup(html, 'html.parser')
        base_domain = urlparse(current_url).netloc
        SKIP_EXTS = {'.jpg', '.png', '.gif', '.css', '.js', '.pdf', '.svg'}

        # 收集教师详情URL
        for a in soup.find_all('a', href=True):
            href = a['href'].strip()
            if not href or href.startswith('#') or href.startswith('javascript:'):
                continue
            full = urljoin(current_url, href)
            parsed = urlparse(full)
            if parsed.netloc != base_domain:
                continue
            if any(parsed.path.lower().endswith(ext) for ext in SKIP_EXTS):
                continue
            if full == current_url:
                continue
            if url_looks_like_teacher(full):
                all_teacher_urls.add(full)

        # 找下一页
        next_url = find_next_page_url(soup, current_url)
        if next_url and next_url not in visited_pages:
            current_url = next_url
            page_num += 1
            time.sleep(0.5)
        else:
            break

    print(f'  [{college_name}] Total teacher URLs: {len(all_teacher_urls)}')
    return list(all_teacher_urls)

# ─── 抓取教师详情页内容 ───────────────────────────────────────────────────────

def is_valid_chinese_name(name: str) -> bool:
    """验证中文姓名：1-4个汉字（允许少数民族姓名，但通常≤4）"""
    # 去除空白
    name = name.strip()
    # 检查是否全是中文字符（允许·分隔符用于少数民族）
    cleaned = name.replace('·', '')
    if not cleaned:
        return False
    # 长度检查：1-4个字
    if not (1 <= len(cleaned) <= 4):
        return False
    # 是否含中文
    chinese_chars = sum(1 for c in cleaned if '\u4e00' <= c <= '\u9fff')
    if chinese_chars < len(cleaned) * 0.5:
        return False
    return True

def extract_teacher_name_from_page(soup: BeautifulSoup, url: str) -> str:
    """从详情页提取教师姓名"""
    # 策略1: 找 h1/h2/h3 里的短文本
    for tag in ['h1', 'h2', 'h3', 'h4']:
        for el in soup.find_all(tag):
            text = el.get_text(strip=True)
            if is_valid_chinese_name(text):
                return text

    # 策略2: 找 title 中的名字 (格式: "张三-xxx学院")
    title_tag = soup.find('title')
    if title_tag:
        title_text = title_tag.get_text(strip=True)
        parts = re.split(r'[-—_|]', title_text)
        for part in parts:
            part = part.strip()
            if is_valid_chinese_name(part):
                return part

    # 策略3: 找 class 含 name/teacher 的元素
    for cls_kw in ['name', 'teacher', 'js-name', 'title', 'prof']:
        for el in soup.find_all(class_=re.compile(cls_kw, re.I)):
            text = el.get_text(strip=True)
            if is_valid_chinese_name(text):
                return text

    return ''

def extract_page_content(soup: BeautifulSoup) -> str:
    """提取页面主要内容"""
    # 移除干扰元素
    for tag in soup(['script', 'style', 'noscript', 'nav', 'header', 'footer']):
        tag.decompose()

    NAV_KEYWORDS = ['首页', '导航', '返回', '学院概况', '师资队伍', '党群工作', '招生信息']

    best_el, best_len = None, 0
    for el in soup.find_all(['div', 'article', 'section', 'main', 'td']):
        text = el.get_text(strip=True)
        if len(text) < 100:
            continue
        nav_count = sum(1 for kw in NAV_KEYWORDS if kw in text)
        if nav_count >= 3:
            continue
        if len(text) > best_len:
            best_len = len(text)
            best_el = el

    if best_el:
        content = best_el.get_text(separator='\n', strip=True)
        return re.sub(r'\n{3,}', '\n\n', content)[:5000]
    return soup.get_text(separator='\n', strip=True)[:5000]

def scrape_teacher_detail(url: str) -> dict:
    """
    抓取单个教师详情页
    返回 {'name': str, 'content': str, 'url': str}
    """
    result = {'name': '', 'content': '', 'url': url}
    try:
        html = fetch_html(url)
        if len(html) < 300:
            html = scrape_with_uc(url)
        if not html:
            return result

        soup = BeautifulSoup(html, 'html.parser')
        result['name'] = extract_teacher_name_from_page(soup, url)
        result['content'] = extract_page_content(soup)
    except Exception as e:
        print(f'  [scrape_teacher_detail] ERROR {url}: {e}')
    return result

# ─── 主流程 ───────────────────────────────────────────────────────────────────

def scrape_college(college_name: str, szdw_url: str) -> list:
    """
    爬取单个学院的所有教师信息
    返回 [[college_name, teacher_name, url, content], ...]
    """
    print(f'\n{"="*60}')
    print(f'学院: {college_name}')
    print(f'师资队伍URL: {szdw_url}')

    teacher_urls = collect_all_teacher_urls(szdw_url, college_name)
    if not teacher_urls:
        print(f'  [{college_name}] No teacher URLs found!')
        return []

    records = []
    print(f'  [{college_name}] Scraping {len(teacher_urls)} teacher pages...')

    # 并发抓取（限制并发数避免被封）
    with ThreadPoolExecutor(max_workers=3) as ex:
        futures = {ex.submit(scrape_teacher_detail, url): url for url in teacher_urls}
        for fut in as_completed(futures):
            detail = fut.result()
            records.append([
                college_name,
                detail['name'],
                detail['url'],
                detail['content']
            ])

    print(f'  [{college_name}] Got {len(records)} records')
    return records

def validate_and_filter(records: list) -> list:
    """
    验证并过滤教职工记录：
    - 教师姓名必须是有效中文名（≤4字）
    - 去除姓名为空的记录
    """
    valid = []
    invalid_count = 0
    for row in records:
        college_name, teacher_name, url, content = row
        if not teacher_name:
            invalid_count += 1
            continue
        if not is_valid_chinese_name(teacher_name):
            invalid_count += 1
            continue
        valid.append(row)

    print(f'\n[validate] Total: {len(records)}, Valid: {len(valid)}, Invalid/Empty: {invalid_count}')
    return valid

def main():
    jgsz_url = 'https://www.ujs.edu.cn/jgsz.htm'
    output_file = '江苏大学.csv'

    print('=' * 70)
    print('江苏大学教职工信息爬取')
    print('=' * 70)

    # Step 1: 获取所有学院的师资队伍页
    print('\n[Step 1] 获取学院师资队伍页列表...')
    college_szdw_list = get_school_szdw_main(jgsz_url)
    print(f'\n找到 {len(college_szdw_list)} 个学院的师资队伍页:')
    for c, u in college_szdw_list:
        print(f'  {c}: {u}')

    if not college_szdw_list:
        print('[ERROR] 未找到任何学院，退出')
        return

    # Step 2: 爬取每个学院的教师信息
    print('\n[Step 2] 开始爬取各学院教师信息...')
    all_records = []

    for college_name, szdw_url in college_szdw_list:
        try:
            records = scrape_college(college_name, szdw_url)
            all_records.extend(records)
        except Exception:
            print(f'[ERROR] 爬取 {college_name} 失败:')
            print(traceback.format_exc())

    print(f'\n[Step 2] 共爬取 {len(all_records)} 条原始记录')

    # Step 3: 数据验证
    print('\n[Step 3] 数据验证...')
    valid_records = validate_and_filter(all_records)

    # Step 4: 检查数量，不足200则重新爬取
    if len(valid_records) < 200:
        print(f'\n[WARNING] 有效记录数 {len(valid_records)} < 200，尝试重新爬取...')
        # 对每个学院重试
        retry_records = []
        for college_name, szdw_url in college_szdw_list:
            try:
                records = scrape_college(college_name, szdw_url)
                retry_records.extend(records)
            except Exception:
                print(traceback.format_exc())

        combined = all_records + retry_records
        # 去重（按URL）
        seen_urls = set()
        deduped = []
        for row in combined:
            if row[2] not in seen_urls:
                seen_urls.add(row[2])
                deduped.append(row)
        valid_records = validate_and_filter(deduped)
        print(f'[RETRY] 重新爬取后有效记录: {len(valid_records)}')

    # Step 5: 写入CSV
    print(f'\n[Step 4] 写入 {output_file}...')
    with open(output_file, 'w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['学院名', '教师名', '个人主页url', '个人主页内容'])
        writer.writerows(valid_records)

    print(f'\n✓ 完成！共 {len(valid_records)} 条有效记录写入 {output_file}')

    # 打印统计
    from collections import Counter
    college_counts = Counter(row[0] for row in valid_records)
    print('\n各学院教师数统计:')
    for college, count in sorted(college_counts.items(), key=lambda x: -x[1]):
        print(f'  {college}: {count}')

if __name__ == '__main__':
    main()
