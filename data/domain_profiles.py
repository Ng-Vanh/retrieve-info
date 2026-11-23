#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Cấu hình (Profile) riêng cho từng domain của HUST.
Mỗi domain dùng CMS khác nhau (NukeViet, WordPress, Liferay, ASP.NET...) nên có
quy tắc lọc URL rác và vùng trích xuất nội dung bài viết riêng để đảm bảo an toàn và sạch dữ liệu.
"""

# Boilerplate chung cho mọi trang
COMMON_BOILERPLATE = (
    "sidebar", "widget", "navbar", "nav-menu", "main-menu", "top-menu",
    "breadcrumb", "footer", "header", "comment", "related-post", "related_post",
    "social-share", "share-box", "pagination", "wp-pagenavi", "cookie", "popup",
)

# Cấu hình mặc định theo từng loại CMS
CMS_DEFAULTS = {
    "nukeviet": {
        "main_keywords": (
            "news-content", "bodytext", "detail-content", "hometext",
            "page-content", "main-content", "panel-body", "content-detail",
        ),
        "boilerplate_keywords": COMMON_BOILERPLATE + (
            "news_column", "other-news", "topic", "tags", "social", "qr-code",
        ),
        "skip_url_patterns": (
            r"/banners/click",
            r"/workcalendar/",
            r"/organs/viewsearch",
            r"/rss/?",
            r"/print/?",
            r"/tag/",
            r"www\.scopus\.com",
            r"fbclid=",
            r"utm_",
        ),
        "strip_query_params": ("fbclid", "utm_source", "utm_medium", "utm_campaign"),
    },
    "wordpress": {
        "main_keywords": (
            "entry-content", "post-content", "article-content", "td-post-content",
            "single-content", "page-content", "main-content",
        ),
        "boilerplate_keywords": COMMON_BOILERPLATE + (
            "post-navigation", "nav-links", "author-box", "entry-meta",
        ),
        "skip_url_patterns": (
            r"/page/\d+",
            r"/tag/",
            r"/author/",
            r"/feed/?$",
            r"preview=true",
            r"fbclid=",
            r"utm_",
        ),
        "strip_query_params": ("fbclid", "utm_source", "utm_medium", "utm_campaign"),
    },
    "liferay": {
        "main_keywords": (
            "journal-content-article", "asset-content", "portlet-body",
            "main-content", "article-content", "page-content",
        ),
        "boilerplate_keywords": COMMON_BOILERPLATE + (
            "portlet-topper", "taglib-header", "asset-metadata", "lfr-pagination",
        ),
        "skip_url_patterns": (
            r"p_p_id=",
            r"_82_struts_action",
            r"_82_languageid",
            r"/banners/",
            r"fbclid=",
            r"utm_",
        ),
        "strip_query_params": ("fbclid", "utm_source", "utm_medium", "utm_campaign", "inheritRedirect", "redirect"),
    },
    "aspnet": {
        "main_keywords": (
            "news-detail", "content-detail", "detail-content", "noidung",
            "maincontent", "main-content", "box_content", "article-content",
        ),
        "boilerplate_keywords": COMMON_BOILERPLATE + (
            "menu-left", "left-menu", "right-panel", "tin-lien-quan",
        ),
        "skip_url_patterns": (
            r"login",
            r"logout",
            r"print",
            r"fbclid=",
            r"utm_",
        ),
        "strip_query_params": ("fbclid", "utm_source", "utm_medium", "utm_campaign"),
    },
}


# Danh sách profile riêng cho từng domain
DOMAIN_PROFILES = {
    "soict": {
        "hosts": ("soict.hust.edu.vn", "www.soict.hust.edu.vn"),
        "cms": "wordpress",
        "description": "Trường CNTT & Truyền thông (WordPress)",
    },
    "sme": {
        "hosts": ("sme.hust.edu.vn",),
        "cms": "nukeviet",
        "description": "Trường Cơ khí (NukeViet)",
    },
    "smse": {
        "hosts": ("smse.hust.edu.vn",),
        "cms": "nukeviet",
        "description": "Trường Vật liệu (NukeViet)",
    },
    "scls": {
        "hosts": ("scls.hust.edu.vn",),
        "cms": "nukeviet",
        "description": "Trường Hóa & Khoa học Sự sống (NukeViet)",
    },
    "seee": {
        "hosts": ("seee.hust.edu.vn",),
        "cms": "nukeviet",
        "description": "Trường Điện - Điện tử (NukeViet)",
    },
    "fed": {
        "hosts": ("fed.hust.edu.vn",),
        "cms": "nukeviet",
        "description": "Khoa Khoa học & Công nghệ Giáo dục (NukeViet)",
    },
    "sep": {
        "hosts": ("sep.hust.edu.vn",),
        "cms": "nukeviet",
        "description": "Khoa Vật lý Kỹ thuật (NukeViet)",
    },
    "fami": {
        "hosts": ("fami.hust.edu.vn",),
        "cms": "wordpress",
        "description": "Khoa Toán - Tin",
    },
    "clc": {
        "hosts": ("clc.hust.edu.vn",),
        "cms": "wordpress",
        "description": "Trung tâm Khảo thí Ngoại ngữ & Trao đổi văn hóa (WordPress)",
    },
    "sem": {
        "hosts": ("sem.hust.edu.vn",),
        "cms": "wordpress",
        "description": "Trường Kinh tế (WordPress)",
    },
    "sofl": {
        "hosts": ("sofl.hust.edu.vn",),
        "cms": "liferay",
        "description": "Khoa Ngoại ngữ (Liferay Portal)",
    },
    "fpt": {
        "hosts": ("fpt.hust.edu.vn",),
        "cms": "liferay",
        "description": "Khoa Lý luận Chính trị (Liferay Portal)",
    },
    "ctt": {
        "hosts": ("ctt.hust.edu.vn",),
        "cms": "aspnet",
        "description": "Cổng thông tin đào tạo (ASP.NET MVC/WebForms)",
        "skip_url_patterns": (
            r"DisplayListBaiViet",
            r"login",
            r"fbclid=",
            r"utm_",
        ),
    },
    "sdh": {
        "hosts": ("sdh.hust.edu.vn",),
        "cms": "aspnet",
        "description": "Viện Sau đại học (ASP.NET WebForms)",
    },
    "ctsv": {
        "hosts": ("ctsv.hust.edu.vn",),
        "cms": "wordpress",
        "description": "Ban Công tác Sinh viên",
    },
    "ts": {
        "hosts": ("ts.hust.edu.vn",),
        "cms": "wordpress",
        "description": "Cổng thông tin Tuyển sinh",
    },
    "library": {
        "hosts": ("library.hust.edu.vn",),
        "cms": "nukeviet",
        "description": "Thư viện Tạ Quang Bửu",
    },
    "hust": {
        "hosts": ("hust.edu.vn", "www.hust.edu.vn"),
        "cms": "nukeviet",
        "description": "Cổng thông tin chính Đại học Bách khoa Hà Nội",
    },
}

# Alias hỗ trợ gõ tắt/gõ nhầm
DOMAIN_ALIASES = {
    "sms3": "smse",
}


def get_domain_profile(domain_key: str) -> dict:
    """Lấy cấu hình hợp nhất (CMS defaults + domain overrides) cho một domain."""
    key = DOMAIN_ALIASES.get(domain_key.lower(), domain_key.lower())
    if key not in DOMAIN_PROFILES:
        raise ValueError(
            f"Domain '{domain_key}' chưa được cấu hình. Các domain hỗ trợ: {', '.join(sorted(DOMAIN_PROFILES.keys()))}"
        )

    prof = DOMAIN_PROFILES[key]
    cms_cfg = CMS_DEFAULTS[prof["cms"]]

    return {
        "key": key,
        "hosts": tuple(h.lower() for h in prof["hosts"]),
        "cms": prof["cms"],
        "description": prof["description"],
        "main_keywords": prof.get("main_keywords", cms_cfg["main_keywords"]),
        "boilerplate_keywords": prof.get("boilerplate_keywords", cms_cfg["boilerplate_keywords"]),
        "skip_url_patterns": prof.get("skip_url_patterns", cms_cfg["skip_url_patterns"]),
        "strip_query_params": prof.get("strip_query_params", cms_cfg["strip_query_params"]),
    }
