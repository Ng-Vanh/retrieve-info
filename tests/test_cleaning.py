from data_cleaning import boilerplate, dedupe, metadata, pdf_pages, quality
from data_cleaning.text import fix_tone_marks, normalize_inline, normalize_text


def test_tone_marks():
    src = 'hoà bình, Hoá học, HOÀ, khoẻ, thuỷ lợi, Uỷ ban, tuỳ, luỹ'
    assert fix_tone_marks(src) == 'hòa bình, Hóa học, HÒA, khỏe, thủy lợi, Ủy ban, tùy, lũy'
    # không đụng: âm tiết đóng, qu+y, oai/oay, đã đúng kiểu
    keep = 'toán hoàng khoa quý quỷ ngoài xoay hòa thủy khuya'
    assert fix_tone_marks(keep) == keep


def test_normalize_text():
    s = 'Trường​  Đại học\xa0Bách khoa\r\n\r\n\r\n-----\n|\nThông báo  hoà'
    assert normalize_text(s) == 'Trường Đại học Bách khoa\n\nThông báo hòa'
    assert normalize_text('T r ư ờ n g Đ ạ i') == 'TrườngĐại'
    assert normalize_inline('  Quy chế​  đào tạo ') == 'Quy chế đào tạo'


def test_boilerplate():
    menu = ['Trang chủ', 'Liên hệ', 'VI']
    body = 'nội dung thật ' * 20
    docs = [{'domain': 'x', 'doc_type': 'html', 'url': f'https://x/tin/{i}', 'content': '\n'.join(menu + [f'Bài {i} {body}'])}
            for i in range(30)]
    docs.append({'domain': 'x', 'doc_type': 'html', 'url': 'https://x/tin/sidebar-only', 'content': '\n'.join(menu + ['Tiêu đề'])})
    docs.append({'domain': 'x', 'doc_type': 'html', 'url': 'https://x/lien-he', 'content': '\n'.join(menu + ['Tel 0243'])})
    bp = boilerplate.learn(docs)
    lines = boilerplate.lines_for(bp, 'x', 'https://x/tin/1')
    assert set(menu) <= lines
    new, n, flag = boilerplate.strip(docs[0]['content'], '', lines, docs[0]['url'])
    assert new == f'Bài 0 {body}'.strip() and n > 0 and flag is None
    new, n, flag = boilerplate.strip(docs[-2]['content'], 'Tiêu đề', lines, docs[-2]['url'])
    assert new == 'Tiêu đề' and flag == 'thin'  # chỉ có sidebar: không giữ lại menu
    new, n, flag = boilerplate.strip(docs[-1]['content'], '', lines, docs[-1]['url'])
    assert new == docs[-1]['content'] and flag == 'bp_suspect'  # trang liên hệ: giữ nguyên
    new, n, flag = boilerplate.strip('\n'.join(menu + ['Trần Thị Hậu', 'ThS']), '', lines, 'https://x/vi/con-nguoi/tran-thi-hau')
    assert new == 'Trần Thị Hậu\nThS' and flag is None  # hồ sơ người: ngắn là bình thường


def test_menu_block():
    menu = [f'Mục {i}' for i in range(5)]
    docs = [{'domain': 'y', 'doc_type': 'html', 'url': f'https://y/a/{i}', 'content': '\n'.join(menu + ['nội dung thật số ' + str(i) * 50])}
            for i in range(40)]
    docs += [{'domain': 'y', 'doc_type': 'html', 'url': f'https://y/b/{i}', 'content': 'bài khác ' + str(i) * 80 + '\nMục 1\nkết'}
             for i in range(400)]
    bp = boilerplate.learn(docs)
    menu_set = boilerplate.menu_for(bp, 'y')
    assert set(menu) <= menu_set
    new, _, _ = boilerplate.strip(docs[0]['content'], '', boilerplate.lines_for(bp, 'y', docs[0]['url']), docs[0]['url'], menu_set)
    assert 'Mục' not in new
    single = 'bài viết dài ' * 20 + '\nMục 1\nkết luận của bài'
    new, _, _ = boilerplate.strip(single, '', set(), 'https://y/c/1', menu_set)
    assert new == single  # dòng menu đứng lẻ, không thành khối: giữ


def test_title_cleanup():
    assert quality.clean_title('» Đơn vị đào tạo | Trường Điện', {'Trường Điện'}) == 'Đơn vị đào tạo'
    d = {'title': 'No data', 'url': 'https://r/smse-lab/tin-tuc', 'content': 'Trường Vật liệu\nTrang chủ >> Tin >> A\nTin tức hợp tác quốc tế'}
    assert quality.fix_title(d, set(), set(), {'Trường Vật liệu'}) == ('Tin tức hợp tác quốc tế', 'content')
    d['content'] = 'Trường Vật liệu'
    assert quality.fix_title(d, set(), set(), {'Trường Vật liệu'}) == ('smse lab tin tuc', 'url')


def _doc(i, title, text, url=None):
    return {'doc_id': str(i), 'url': url or f'https://a.hust.edu.vn/{i}', 'title': title, 'content': text,
            'quality_flags': [], 'lang': 'vi', 'updated_at': i}


def test_near_dup_respects_numbers():
    body = ' '.join(f'từ{i}' for i in range(200))
    docs = [_doc(1, 'Danh sách thi VSTEP 03/04/2026', body + ' a'),
            _doc(2, 'Danh sách thi VSTEP 05/01/2026', body + ' b'),
            _doc(3, 'Tuyển sinh', body + ' c', url='https://a.hust.edu.vn/tuyen-sinh-dai-hoc-dai'),
            _doc(4, 'Tuyển sinh', body + ' d', url='https://a.hust.edu.vn/ts')]
    n, clusters = dedupe.near(docs)
    assert n == 1 and docs[2]['duplicate_of'] == '4'
    assert not docs[0].get('duplicate_of') and not docs[1].get('duplicate_of')


def test_pdf_rebuild():
    pages = [f'ĐẠI HỌC BÁCH KHOA HÀ NỘI\nĐiều {i}. Nội dung điều\nkhoản tiếp theo\nTrang {i}' for i in range(1, 6)]
    out = pdf_pages.rebuild(pages)
    assert 'ĐẠI HỌC BÁCH KHOA' not in out and 'Trang 3' not in out
    assert 'Điều 2. Nội dung điều khoản tiếp theo' in out


def test_lang_flags_title_meta():
    assert quality.language('Thông báo về việc đăng ký học phần học kỳ mới cho sinh viên ' * 3, 'u') == 'vi'
    assert quality.language('The university announces the new admission policy for students ' * 3, 'u') == 'en'
    ids = '\n'.join(f'{i}. Nguyễn Văn A 2021{i:04d}' for i in range(25))
    assert 'personal_list' in quality.flags({'content': ids, 'url': 'u', 'doc_type': 'xlsx'})
    d = {'title': 'No data', 'url': 'https://x/vi/news/quy-che-dao-tao-655917.html', 'content': 'abc'}
    assert quality.fix_title(d, set(), set()) == ('quy che dao tao', 'url')
    assert metadata.published_at('https://x/2024/05/bai', '') == '2024-05-01'
    assert metadata.published_at('u', 'Hà Nội, ngày 12 tháng 3 năm 2023') == '2023-03-12'
    lg = metadata.legal('ĐẠI HỌC BÁCH KHOA HÀ NỘI\nSố: 123/QĐ-ĐHBK\nQUYẾT ĐỊNH\nHà Nội, ngày 1 tháng 9 năm 2023\nĐiều 1. A\nĐiều 2. B')
    assert lg['doc_number'] == '123/QĐ-ĐHBK' and lg['issued_at'] == '2023-09-01' and len(lg['sections']) == 2
    assert lg['issuer'] == 'ĐẠI HỌC BÁCH KHOA HÀ NỘI'
    assert metadata.category('https://x/tuyen-sinh/a', '') == 'admission'
