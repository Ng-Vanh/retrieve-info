# Báo cáo Thu thập Dữ liệu URL Hệ sinh thái `hust.edu.vn`

Tài liệu này tổng hợp phương pháp thu thập, thống kê số lượng domain/URL thực tế và đánh giá chất lượng tập dữ liệu phục vụ giai đoạn bóc tách nội dung (Content Extraction) cho hệ thống tìm kiếm Đại học Bách khoa Hà Nội (HUST).

---

## 1. Phương pháp thu thập dữ liệu (Crawler Architecture)

Quá trình thu thập URL (Stage 1: URL Discovery) được thực hiện bằng script Python tự xây dựng tại [data/crawl_urls.py](data/crawl_urls.py).

### 1.1. Kiến trúc & Thuật toán
* **Mô hình đa luồng (Producer–Consumer Queue):** Sử dụng `queue.Queue` kết hợp `threading` (chạy song song 10–15 luồng qua `requests.Session` có `HTTPAdapter` retry và connection pooling).
* **Phạm vi & Độ sâu:** Bắt đầu từ danh sách 20 trang hạt giống (`DEFAULT_SEEDS` trong [data/seeds.txt](data/seeds.txt)), chạy đệ quy không giới hạn độ sâu với cờ `--allow-all-hust` để mở rộng sang toàn bộ các subdomain thuộc `*.hust.edu.vn`.
* **Khử trùng lặp & Cơ chế chạy tiếp (Resume):**
  * Duy trì 2 tập hợp `set` trên bộ nhớ: `discovered_set` (toàn bộ URL duy nhất phát hiện được) và `visited_set` (các URL đã tải HTML và bóc tách xong thẻ `<a href>`).
  * Ghi streaming theo thời gian thực ra 2 file: `data/hust_urls.txt` (lưu qua Git LFS, dung lượng ~223 MB) và `data/hust_urls.txt.visited.txt` (~28 MB), cho phép ngắt (`Ctrl+C`) và chạy tiếp mà không bị lặp.

### 1.2. Quy tắc chuẩn hóa & Lọc URL
* **Chuẩn hóa (`normalize_url`):** Loại bỏ fragment (`#anchor`), đưa tên miền về chữ thường, chuẩn hóa dấu `/` cuối đường dẫn và chuyển các đường dẫn tương đối (`urljoin`) thành URL tuyệt đối.
* **Loại trừ trang nội bộ/xác thực (`EXCLUDE_PATTERNS`):** Tự động bỏ qua các trang yêu cầu đăng nhập hoặc hệ thống ứng dụng nội bộ như `sso.hust.edu.vn`, `mail.hust.edu.vn`, `dk-sis.hust.edu.vn`, `dk-sie.hust.edu.vn`, `qldt.hust.edu.vn`, `lms.hust.edu.vn`, `login`, `logout`, `mailto:`, `javascript:`, `tel:`.
* **Phân loại tài nguyên:**
  * Bỏ qua hoàn toàn các file tĩnh/media (`.jpg`, `.png`, `.svg`, `.css`, `.js`, `.mp4`, `.zip`...).
  * Giữ lại URL của các file văn bản/tài liệu (`.pdf`, `.doc`, `.docx`, `.xls`, `.xlsx`, `.ppt`, `.pptx`) trong tập kết quả để phục vụ bóc tách ở giai đoạn 2, nhưng không crawl đệ quy bên trong file nhị phân.

---

## 2. Thống kê kết quả thu thập thực tế

Dữ liệu kiểm kê trực tiếp từ tập kết quả thu thập được:

| Chỉ số | Tập phát hiện (`hust_urls.txt`) | Tập đã duyệt HTML (`hust_urls.txt.visited.txt`) |
|---|---:|---:|
| **Tổng số URL duy nhất** | **1,101,498** | **195,210** |
| **Số domain/subdomain duy nhất** | **139** | **137** |
| **URL có tham số truy vấn (`?`)** | **1,023,854 (92.95%)** | **129,958 (66.57%)** |

### 2.1. Phân bố URL theo Top 30 Domain (`hust_urls.txt`)

| STT | Domain / Subdomain | Số lượng URL | Tỷ lệ |
|---:|---|---:|---:|
| 1 | `dlib.hust.edu.vn` | 1,031,711 | **93.66%** |
| 2 | `hust.edu.vn` | 24,147 | 2.19% |
| 3 | `scls.hust.edu.vn` | 7,962 | 0.72% |
| 4 | `clc.hust.edu.vn` | 3,838 | 0.35% |
| 5 | `research.hust.edu.vn` | 3,459 | 0.31% |
| 6 | `library.hust.edu.vn` | 3,001 | 0.27% |
| 7 | `sme.hust.edu.vn` | 2,957 | 0.27% |
| 8 | `smse.hust.edu.vn` | 2,336 | 0.21% |
| 9 | `fami.hust.edu.vn` | 2,055 | 0.19% |
| 10 | `soict.hust.edu.vn` | 2,016 | 0.18% |
| 11 | `ctt.hust.edu.vn` | 1,760 | 0.16% |
| 12 | `sofl.hust.edu.vn` | 1,472 | 0.13% |
| 13 | `bktextile.hust.edu.vn` | 1,434 | 0.13% |
| 14 | `fed.hust.edu.vn` | 1,385 | 0.13% |
| 15 | `sem.hust.edu.vn` | 1,293 | 0.12% |
| 16 | `sep.hust.edu.vn` | 1,278 | 0.12% |
| 17 | `fpt.hust.edu.vn` | 1,171 | 0.11% |
| 18 | `seee.hust.edu.vn` | 1,147 | 0.10% |
| 19 | `inest.hust.edu.vn` | 970 | 0.09% |
| 20 | `sdh.hust.edu.vn` | 657 | 0.06% |
| 21 | `svbk.hust.edu.vn` | 627 | 0.06% |
| 22 | `users.soict.hust.edu.vn` | 465 | 0.04% |
| 23 | `cdt.hust.edu.vn` | 449 | 0.04% |
| 24 | `www.hust.edu.vn` | 443 | 0.04% |
| 25 | `iet.hust.edu.vn` | 430 | 0.04% |
| 26 | `act.hust.edu.vn` | 420 | 0.04% |
| 27 | `sis.hust.edu.vn` | 357 | 0.03% |
| 28 | `ctt-daotao.hust.edu.vn` | 312 | 0.03% |
| 29 | `icpt.hust.edu.vn` | 230 | 0.02% |
| 30 | `icech.hust.edu.vn` | 135 | 0.01% |
| — | *109 domain/subdomain khác* | *~1,581* | *~0.14%* |

### 2.2. Thống kê định dạng tệp tài liệu (ngoài trang động)
* **Trang HTML tĩnh (`.html`):** 28,263 URLs
* **Tài liệu văn bản/biểu mẫu (tổng 4,426 URLs ở nhóm ngoài `dlib`):**
  * `.pdf`: 3,620
  * `.doc` / `.docx`: 580 (308 `.doc`, 272 `.docx`)
  * `.xls` / `.xlsx`: 215 (43 `.xls`, 172 `.xlsx`)
  * `.ppt` / `.pptx`: 11 (1 `.ppt`, 10 `.pptx`)
* **Trang động (`.aspx`, `.php`) và đường dẫn không đuôi:** Phần lớn các tin tức, thông báo, bài viết trên `hust.edu.vn`, `ctt.hust.edu.vn`, `soict.hust.edu.vn`...

---

## 3. Đánh giá hiện tượng "Hơn 90% URL đến từ Thư viện số và không dùng được"

Nhận định của bạn là **hoàn toàn chính xác**: tên miền Thư viện số `dlib.hust.edu.vn` chiếm tới **1,031,711 / 1,101,498 URLs (93.66%)**, trong khi toàn bộ 138 domain còn lại của Đại học Bách khoa Hà Nội chỉ chiếm **69,787 URLs (6.34%)**.

### 3.1. Phân rã cấu trúc URL bên trong `dlib.hust.edu.vn`

| Nhóm đường dẫn trên `dlib.hust.edu.vn` | Số lượng URL | Tỷ lệ trong `dlib` | Giá trị cho Search Engine |
|---|---:|---:|---|
| `/search` *(tổ hợp query lọc & phân trang)* | **940,449** | **91.15%** | **Không dùng được** (Bẫy crawler) |
| `/browse/*` *(subject, author, type, title...)* | 35,706 | 3.46% | **Không dùng được** (Trang danh mục phân trang) |
| `/entities/publication/*` | 37,916 | 3.68% | Thấp (Chỉ có metadata thư mục, không có file) |
| `/entities/person/*` | 16,575 | 1.61% | Thấp (Trang hồ sơ tác giả) |
| `/handle/HUST/*`, `/server/opensearch`, khác | 1,065 | 0.10% | Rất thấp |
| **File PDF tải trực tiếp (`.pdf`)** | **0** | **0.00%** | — |

### 3.2. Nguyên nhân kỹ thuật khiến dữ liệu `dlib.hust.edu.vn` không dùng được
1. **Bẫy tổ hợp tìm kiếm phân trang (Faceted Search Explosion — 940,449 URLs):**
   Hệ thống `dlib.hust.edu.vn` (nền tảng DSpace 7) sinh ra các đường dẫn dạng:
   * `https://dlib.hust.edu.vn/search?f.entityType=Person,equals&spc.page=1`
   * `https://dlib.hust.edu.vn/search?query=`
   * `https://dlib.hust.edu.vn/search?spc.page=1`
   Mỗi tổ hợp bộ lọc (`author`, `subject`, `date`, `page`...) tạo thành một URL mới có query string khác nhau nhưng chỉ hiển thị lại danh sách kết quả tìm kiếm thay vì nội dung tài liệu gốc. Riêng nhóm `/search` đã chiếm **85.38%** toàn bộ 1.1 triệu URL thu thập được.
2. **Không tiếp cận được toàn văn tài liệu (0 URL `.pdf`):**
   DSpace 7 vận hành theo kiến trúc Single Page Application (Angular) kết hợp xác thực nội bộ để bảo vệ bản quyền luận văn/giáo trình. Crawler HTML thông thường chỉ lấy được khung trang hoặc metadata rút gọn, không thể thu thập file PDF toàn văn.

---

## 4. Kết luận & Đề xuất lọc dữ liệu cho Giai đoạn 2

1. **Làm sạch tập URL trước khi bóc tách nội dung:**
   Loại bỏ hoàn toàn `dlib.hust.edu.vn` (hoặc loại bỏ các URL `/search` và `/browse`) giúp giảm khối lượng cần xử lý từ **1,101,498 URLs** xuống còn **69,787 URLs sạch** thuộc 138 domain cốt lõi (`hust.edu.vn`, `ctt`, `ctsv`, `soict`, `sme`, `seee`, `scls`, `clc`, `library`...).
2. **Tập trung tài nguyên bóc tách:**
   Trong **69,787 URLs sạch** này, dữ liệu có giá trị tìm kiếm rất cao, gồm hàng chục nghìn bài viết HTML (quy chế, thông báo đào tạo, học bổng, tuyển sinh, thông tin giảng viên) và **4,426 file tài liệu đính kèm** (`.pdf`, `.doc`/`.docx`, `.xls`/`.xlsx`, `.ppt`/`.pptx`).
3. **Cập nhật bộ lọc cho crawler (nếu crawl lại):**
   Bổ sung `dlib\.hust\.edu\.vn/search` và `dlib\.hust\.edu\.vn/browse` (hoặc toàn bộ `dlib\.hust\.edu\.vn`) vào `EXCLUDE_PATTERNS` trong [data/crawl_urls.py](data/crawl_urls.py) để tránh lãng phí tài nguyên mạng vào bẫy phân trang.
