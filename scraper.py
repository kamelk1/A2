import json
import re
from collections import Counter
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urldefrag, urljoin, urlparse, urlunparse

ALLOWED_DOMAINS = (
    "ics.uci.edu",
    "cs.uci.edu",
    "informatics.uci.edu",
    "stat.uci.edu",
)

STOP_WORDS = {
    "a", "about", "above", "after", "again", "against", "all", "am", "an", "and",
    "any", "are", "as", "at", "be", "because", "been", "before", "being", "below",
    "between", "both", "but", "by", "can", "could", "did", "do", "does", "doing",
    "down", "during", "each", "few", "for", "from", "further", "had", "has", "have",
    "having", "he", "her", "here", "hers", "herself", "him", "himself", "his", "how",
    "i", "if", "in", "into", "is", "it", "its", "itself", "just", "me", "more",
    "most", "my", "myself", "no", "nor", "not", "now", "of", "off", "on", "once",
    "only", "or", "other", "our", "ours", "ourselves", "out", "over", "own", "s",
    "same", "she", "should", "so", "some", "such", "t", "than", "that", "the",
    "their", "theirs", "them", "themselves", "then", "there", "these", "they", "this",
    "those", "through", "to", "too", "under", "until", "up", "very", "was", "we",
    "were", "what", "when", "where", "which", "while", "who", "whom", "why", "will",
    "with", "you", "your", "yours", "yourself", "yourselves",
}

REPORT_TEXT_FILE = "crawl_report.txt"
REPORT_JSON_FILE = "crawl_report.json"

visited_pages = set()
subdomain_counts = Counter()
word_frequencies = Counter()
longest_page = {"url": "", "word_count": 0}


class LinkTextParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.text_parts = []
        self.ignored_tag_depth = 0

    def handle_starttag(self, tag, attrs):
        lower_tag = tag.lower()
        if lower_tag in {"script", "style", "noscript"}:
            self.ignored_tag_depth += 1
        if lower_tag == "a":
            for attr_name, attr_value in attrs:
                if attr_name.lower() == "href" and attr_value:
                    self.links.append(attr_value.strip())

    def handle_endtag(self, tag):
        if tag.lower() in {"script", "style", "noscript"} and self.ignored_tag_depth > 0:
            self.ignored_tag_depth -= 1

    def handle_data(self, data):
        if self.ignored_tag_depth == 0:
            cleaned = data.strip()
            if cleaned:
                self.text_parts.append(cleaned)


def scraper(url, resp):
    links = extract_next_links(url, resp)
    return [link for link in links if is_valid(link)]


def extract_next_links(url, resp):
    if resp.status != 200 or not resp.raw_response:
        return []

    content_type = resp.raw_response.headers.get("Content-Type", "").lower()
    if "text/html" not in content_type:
        return []

    final_url = canonicalize_url(resp.url or url)
    html = resp.raw_response.content.decode("utf-8", errors="ignore")
    parser = LinkTextParser()

    try:
        parser.feed(html)
    except Exception:
        return []

    record_page_data(final_url, parser.text_parts)

    next_links = []
    for link in parser.links:
        absolute_url = canonicalize_url(urljoin(final_url, link))
        if absolute_url:
            next_links.append(absolute_url)

    return next_links


def canonicalize_url(url):
    if not url:
        return None

    defragmented, _ = urldefrag(url.strip())
    parsed = urlparse(defragmented)
    normalized_netloc = parsed.netloc.lower()

    return urlunparse((
        parsed.scheme.lower(),
        normalized_netloc,
        parsed.path,
        parsed.params,
        parsed.query,
        "",
    ))


def record_page_data(url, text_parts):
    if not url or url in visited_pages:
        return

    visited_pages.add(url)
    subdomain_counts[urlparse(url).netloc] += 1

    words = re.findall(r"[a-z0-9]+", " ".join(text_parts).lower())
    if len(words) > longest_page["word_count"]:
        longest_page["url"] = url
        longest_page["word_count"] = len(words)

    for word in words:
        if word not in STOP_WORDS:
            word_frequencies[word] += 1

    write_report_files()


def write_report_files():
    report = {
        "unique_pages": len(visited_pages),
        "longest_page": longest_page,
        "top_50_words": word_frequencies.most_common(50),
        "subdomains": sorted(subdomain_counts.items()),
    }

    with open(REPORT_JSON_FILE, "w", encoding="utf-8") as report_json:
        json.dump(report, report_json, indent=2)

    with open(REPORT_TEXT_FILE, "w", encoding="utf-8") as report_text:
        report_text.write(f"Unique pages: {report['unique_pages']}\n")
        report_text.write(
            f"Longest page: {longest_page['url']} ({longest_page['word_count']} words)\n\n"
        )

        report_text.write("Top 50 words (without stop words):\n")
        for word, count in report["top_50_words"]:
            report_text.write(f"{word}: {count}\n")

        report_text.write("\nSubdomains:\n")
        for subdomain, count in report["subdomains"]:
            report_text.write(f"{subdomain}, {count}\n")


def has_trap_pattern(parsed):
    path = parsed.path.lower()
    query = parsed.query.lower()
    segments = [segment for segment in path.split("/") if segment]
    query_params = parse_qsl(query, keep_blank_values=True)

    if len(path) > 200 or len(query) > 200:
        return True
    if len(segments) > 12 or len(query_params) > 5:
        return True
    if len(set(segments)) + 3 < len(segments):
        return True
    if any(key in {"replytocom", "share", "ical", "output", "print"} for key, _ in query_params):
        return True
    if any(token in path for token in ("/calendar", "/event", "/events", "/wp-admin", "/wp-content")):
        return True

    return False


def is_allowed_domain(netloc):
    return any(netloc == domain or netloc.endswith(f".{domain}") for domain in ALLOWED_DOMAINS)


def is_valid(url):
    try:
        normalized = canonicalize_url(url)
        parsed = urlparse(normalized)

        if parsed.scheme not in {"http", "https"}:
            return False
        if not is_allowed_domain(parsed.netloc):
            return False
        if has_trap_pattern(parsed):
            return False

        return not re.match(
            r".*\.(css|js|bmp|gif|jpe?g|ico"
            + r"|png|tiff?|mid|mp2|mp3|mp4"
            + r"|wav|avi|mov|mpeg|ram|m4v|mkv|ogg|ogv|pdf"
            + r"|ps|eps|tex|ppt|pptx|doc|docx|xls|xlsx|names"
            + r"|data|dat|exe|bz2|tar|msi|bin|7z|psd|dmg|iso"
            + r"|epub|dll|cnf|tgz|sha1"
            + r"|thmx|mso|arff|rtf|jar|csv"
            + r"|rm|smil|wmv|swf|wma|zip|rar|gz)$",
            parsed.path.lower(),
        )

    except TypeError:
        print("TypeError for", url)
        raise
