# Hướng dẫn crawl nội dung (chia việc theo host)

> Tình trạng 06/12: part-2..4 (chia theo host) đã chạy trên máy Tú; `ctt` đã ngừng → crawl tin eHUST
> (`discover_urls.py`); `fami` lấy từ sitemap, `research` BFS lại. **Việc còn lại: part-1 (mục dưới).**

Danh sách cần crawl: `data/crawl_input/urls_todo.tsv` — **47.617 URL** (32.250 nếu bỏ `dlib`), đã:
- lọc rác (tag, author, phân trang, tìm kiếm, feed, savefile, action Liferay, host cần đăng nhập, ảnh/css/js…) bằng `data/clean_urls.py`;
- trừ 10.064 URL đã có trên HF `ngvanh22/hust_dataset` bằng `data/make_todo.py`.

## 1. Cài đặt
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-content.txt   # aiohttp, lxml, pymupdf, python-docx, openpyxl, python-pptx, trafilatura
python -m pytest tests -q                 # smoke test offline: HTML + PDF + DOCX + XLSX
```

## 2. Chia phần (1 người chạy lệnh này rồi gửi thư mục part cho từng người)
```bash
python prepare_crawl.py data/crawl_input/urls_todo.tsv --parts 4 --out crawl_parts
```
- Mỗi host chỉ nằm trong **đúng 1 phần**, nên không ai crawl trùng host với ai, và mỗi host chỉ chịu 1 kết nối.
- **Host chung server (cùng IP) luôn nằm cùng 1 phần và chung 1 rate limit** (`rate_group` trong toml).
  Lý do: `hust.edu.vn`, `scls`, `sme`, `smse`, `fpt`, `fed`, `svbk`, `act`, `cdt`, `icpt`, `iet` cùng ở
  `202.191.59.134`; server này trả 429 cho cả nhóm cùng lúc khi mỗi host chạy 1 req/3s riêng.
  → part chứa nhóm này (~18k URL, delay 10s) là phần **chậm nhất (~2 ngày)**; các phần khác vài giờ.
- `dlib.hust.edu.vn` bị bỏ mặc định (đang 403).
- Chạy thử nhỏ: thêm `--limit-per-host 5`.

## 3. Chạy (mỗi người 1 phần)
```bash
python crawl-content.py run --config crawl_parts/part-1/crawl.toml --source crawl_parts/part-1 \
    --output output_part-1 --producer-done-file crawl_parts/part-1/DONE
python crawl-content.py status --config crawl_parts/part-1/crawl.toml --output output_part-1   # xem tiến độ
```
- Ctrl+C rồi chạy lại cùng lệnh là **resume** (trạng thái lưu trong `output_part-1/content.sqlite3`).
- Kết quả: `output_part-1/<host>.jsonl` (schema giống dataset HF + `doc_type`: html/pdf/docx/xlsx/pptx).
- Nộp lại: gửi các file `*.jsonl` (không cần sqlite).

## Part-1: hust.edu.vn + 10 site chung server — chia cho Huy, Hiếu, Việt Anh, Lâm

`data/crawl_input/part1_urls.txt` (18.133 URL) = 11 host cùng server `202.191.59.134`:
`hust.edu.vn` (12.784), `scls`, `sme`, `smse`, `fed`, `svbk`, `fpt`, `cdt`, `act`, `icpt`, `iet`.
Không chia theo host được (1 host quá lớn) → **mỗi người nhận 1/4 URL của mọi host**, chạy từ máy mình:

```bash
git checkout feat/crawl-docs-split && pip install -r requirements-content.txt
python prepare_crawl.py data/crawl_input/part1_urls.txt --parts 4 --by-url \
    --names huy,hieu,vietanh,lam --out crawl_parts_p1      # ai chạy cũng ra kết quả giống nhau
# Huy: P=huy | Hiếu: P=hieu | Việt Anh: P=vietanh | Lâm: P=lam
python crawl-content.py run --config crawl_parts_p1/$P/crawl.toml --source crawl_parts_p1/$P \
    --output output_p1_$P --producer-done-file crawl_parts_p1/$P/DONE
```
- Mỗi người ~4.530 URL, **1 request / 10s** tới server này → **~12–13 giờ**, máy cần chạy liên tục
  (Ctrl+C / tắt máy thì chạy lại đúng lệnh trên để resume).
- Tổng 4 người ≈ 0,4 req/s tới server — thấp hơn nhiều mức từng gây 429 (~3 req/s từ 1 máy).
  **Không** giảm `delay`, không chạy 2 tiến trình trên cùng máy/mạng.
- Gặp trang "Hãy đợi..." (chống flood) crawler tự nghỉ 30 phút; nếu nghỉ liên tục, báo nhóm.
- Xong: gửi `output_p1_$P/*.jsonl`.

## Quy tắc lịch sự (đã cấu hình sẵn trong `crawl.toml`, đừng tăng)
- 1 kết nối/host, delay 3s; `hust.edu.vn` delay 10s, gặp trang chống flood "Hãy đợi..." thì nghỉ 30 phút.
- Gặp 429/403 có Retry-After/5xx: tự nghỉ (cooldown) và lùi dần. Tôn trọng `robots.txt`.
- **Không** đổi IP/VPN/User-Agent để né chặn, không tăng `concurrency`.

## Crawler xử lý gì
| Loại | Cách lấy | Ghi chú |
|---|---|---|
| HTML | selector riêng theo site → `article/main` → **trafilatura** (site không có khung chuẩn, vd NukeViet) | bỏ menu/footer; trang lỗi/404 mềm/captcha bị loại |
| PDF | pymupdf (≤200 trang) | PDF scan (không có chữ) → FAILED_PERMANENT `no_text` |
| DOCX / XLSX / PPTX | python-docx (cả bảng) / openpyxl (≤5000 dòng/sheet) / python-pptx | tiêu đề lấy từ metadata, nếu chung chung thì từ tên file |
| .doc / .xls / .ppt cũ | không trích xuất | FAILED_PERMANENT `Legacy` |

## Đã biết (smoke test thật 06/12/2026)
- Nhiều file upload cũ đã chết (404), nhất là `ctt.hust.edu.vn/Upload/...` và `fami.../wp-content/uploads` → bình thường.
- Một số DOCX cũ dùng font TCVN3/VNI (chữ kiểu `Nghiªn cøu`) → chưa chuyển mã, xử lý ở bước làm sạch.
- `robots.txt` trả về trang HTML (vd `ctsv`) → coi như không có robots.txt (trước đây retry mãi).
- `scls` (NukeViet) redirect thêm "/" cuối → mỗi URL tốn thêm 1 request, crawler tự theo.
