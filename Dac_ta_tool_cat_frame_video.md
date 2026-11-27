# Đặc tả tool cắt frame từ video — chuẩn bị ảnh gán nhãn

| Mục | Nội dung |
| --- | --- |
| Ngày | 15/11/2026 |
| Áp dụng cho | Bước 2 trong `Huong_dan_loc_va_gan_nhan_du_lieu_v2.md` (mục 4, dòng 1–2) và mục 2.4 trong `Huong_dan_gan_nhan_bang_LabelFlow.md` |
| Người đọc | Người viết tool |
| Phạm vi | Trích frame, cắt phần trời, đặt tên, bỏ frame khi xe đứng yên, ghi `frames.csv`. Các bộ lọc mờ / sáng / trùng (v2 mục 4, dòng 3–8) là phần mở rộng, mô tả ở mục 9 |

---

## 1. Tool làm gì (một câu)

Từ mỗi video gốc, lấy **N frame mỗi giây**, **cắt bỏ phần trời phía trên đúng như AI box cắt**, lưu thành PNG tên `<video_id>_<giây>.png`, bỏ bớt frame lúc xe đứng yên, và ghi lại mọi frame vào `frames.csv`.

Kết quả là kho ảnh ứng viên. Người dùng chọn ảnh từ kho này để đưa vào LabelFlow.

---

## 2. Bốn yêu cầu không được sai

Bốn điều dưới đây ảnh hưởng trực tiếp tới chất lượng mô hình hoặc làm hỏng các bước sau. Phải kiểm thử kỹ.

| # | Yêu cầu | Nếu sai thì sao |
| --- | --- | --- |
| R1 | **Cắt phần trời giống hệt AI box, chính xác tới từng pixel** (cùng số hàng bị bỏ, cùng cách làm tròn) | Mô hình học trên khung hình khác với khung hình nó chạy thật trên box |
| R2 | **Tên file đúng dạng `<video_id>_<giây>.png`**, giây tính theo thời điểm thật của frame trong video gốc | `vnroad_build.py` không biết ảnh thuộc video nào; không đối chiếu được với `test_events.csv` |
| R3 | **Không sửa, đổi tên, ghi đè video gốc** | Mất dữ liệu gốc (v2 mục 1.4) |
| R4 | **Ảnh lưu PNG (không mất dữ liệu)**, không JPEG | Nhiễu nén JPEG làm sai ranh giới khi gán nhãn |

---

## 3. Đầu vào

### 3.1. Bảng `videos.csv`

Dùng chung với `Huong_dan_loc_va_gan_nhan_du_lieu_v2.md` mục 3.1, thêm hai cột cho tool (in đậm):

| Cột | Bắt buộc | Ví dụ | Ý nghĩa |
| --- | --- | --- | --- |
| `video_id` | có | `VID_005` | Mã video. Chỉ chữ, số, gạch dưới. Không chứa dấu chấm |
| `tap` | có | `train` / `val` / `test` | Mặc định tool **bỏ qua video `test`** (v2 mục 4: video test giữ nguyên để chạy thuật toán) |
| **`file_goc`** | có | `D:\video_goc\VID_005.mp4` | Đường dẫn video gốc. Đường dẫn tương đối tính từ thư mục chứa `videos.csv` |
| `ty_le_cat_tren` | một trong hai | `0.30` | Tỷ lệ chiều cao bỏ đi ở phía trên |
| **`cat_tren_px`** | một trong hai | `324` | Số hàng pixel bỏ đi ở phía trên. **Nếu có thì ưu tiên hơn `ty_le_cat_tren`** |
| `co_gps` | không | `có` | Dùng cho phát hiện xe đứng yên (mục 6) nếu có file GPS |

Video có cả hai cột cắt mà giá trị không khớp nhau → báo lỗi, không trích.

### 3.2. Tham số dòng lệnh (đề xuất)

```
cat_frame --videos videos.csv --out E:\vnroad\frames_all
          [--fps 2] [--video VID_005 ...] [--include-test]
          [--still-mode off|diff|gps] [--overwrite] [--dry-run]
```

| Tham số | Mặc định | Ý nghĩa |
| --- | --- | --- |
| `--fps` | `2` | Số frame lấy mỗi giây (v2 mục 4) |
| `--video` | tất cả | Chỉ xử lý các video này |
| `--include-test` | tắt | Trích cả video tập test (chỉ dùng khi cần lấy khung cho nhãn sự kiện) |
| `--still-mode` | `diff` | Cách phát hiện xe đứng yên (mục 6) |
| `--overwrite` | tắt | Mặc định: video đã có thư mục đầu ra thì bỏ qua |
| `--dry-run` | tắt | Chỉ in số frame dự kiến và kích thước sau cắt, không ghi file |

---

## 4. Đầu ra

```
<out>/
  VID_005/
    VID_005_00000.0.png
    VID_005_00000.5.png
    ...
  VID_007/
    ...
  frames.csv          # mọi frame đã trích, kể cả frame bị loại
  extract_log.txt     # tham số, phiên bản ffmpeg, thời gian chạy, cảnh báo
```

### 4.1. Quy tắc đặt tên

```
<video_id>_<giây>.png
giây = định dạng "%07.1f" (5 chữ số phần nguyên, 1 chữ số thập phân)
ví dụ: VID_005_00000.0.png, VID_005_00125.5.png, VID_005_03599.5.png
```

- `giây` là **thời điểm của frame tính từ đầu video gốc**, không phải số thứ tự frame (mục 5.3).
- Với `--fps 2` hoặc `--fps 5`, một chữ số thập phân là đủ. Với fps không chia hết 10 (ví dụ 3) thì dùng `%08.2f`. Hai frame trùng tên → báo lỗi, không ghi đè.
- Script `vnroad_build.py` tách `video_id` bằng cách cắt ở dấu gạch dưới **cuối cùng** của tên. Vì vậy `video_id` được phép chứa gạch dưới (`VID_005`), nhưng phần giây thì không.
- LabelFlow khớp nhãn sơ bộ theo tên file bỏ đuôi, nên tên ảnh phải **giữ nguyên** từ đây tới cuối quy trình.

### 4.2. Ảnh

- PNG 8 bit, 3 kênh RGB (không cần kênh alpha).
- Kích thước = `rộng gốc × (cao gốc − cat_tren_px)`. **Không resize** ở bước này: giữ độ phân giải gốc để gán nhãn chính xác. Việc resize về 1024×512 làm trong code huấn luyện.
- Hướng ảnh: đúng chiều như người xem thấy (đã xoay theo metadata, mục 5.4).

### 4.3. `frames.csv`

Mỗi frame trích ra một dòng, **kể cả frame bị loại** (v2 mục 4, dòng 8).

| Cột | Ví dụ | Ý nghĩa |
| --- | --- | --- |
| `ten_anh` | `VID_005_00125.5.png` | Tên file (frame bị loại vẫn có tên, dù không lưu ảnh) |
| `video_id` | `VID_005` | |
| `tap` | `train` | Lấy từ `videos.csv` |
| `giay` | `125.5` | Thời điểm frame (giây, số thực) |
| `pts` | `3765000` | Dấu thời gian gốc của frame trong video |
| `rong`, `cao` | `1920`, `756` | Kích thước ảnh sau khi cắt |
| `cat_tren_px` | `324` | Số hàng đã cắt |
| `giu` | `1` / `0` | Frame có được lưu ảnh không |
| `ly_do_loai` | `dung_yen` | Để trống nếu giữ. Giá trị: `dung_yen`, và các lý do của mục 9 (`mo`, `toi`, `chay_sang`, `trung`…) |
| `chuyen_dong` | `3.8` | Điểm chuyển động dùng để quyết định đứng yên (mục 6) |

Ghi `frames.csv` theo kiểu **thêm vào**: chạy lại cho một video thì xóa các dòng cũ của video đó rồi ghi dòng mới, không đụng tới video khác.

---

## 5. Cách trích frame — chi tiết

### 5.1. Quy trình cho mỗi video

```
1. Đọc thông tin video bằng ffprobe: rộng, cao, góc xoay, start_time, thời lượng, codec.
2. Tính cat_tren_px (mục 5.2). Kiểm tra 0 ≤ cat_tren_px < cao.
3. Giải mã video, lấy mẫu theo --fps (mục 5.3), xoay đúng chiều (mục 5.4).
4. Với mỗi frame lấy mẫu:
   a. Chuyển sang RGB 8 bit.
   b. Cắt bỏ cat_tren_px hàng phía trên (cắt trên ảnh RGB, mục 5.2).
   c. Tính điểm chuyển động, quyết định giữ/loại (mục 6).
   d. Nếu giữ: lưu PNG. Luôn ghi một dòng frames.csv.
5. Ghi extract_log.txt: số frame trích, giữ, loại theo lý do, thời gian chạy.
```

### 5.2. Cắt phần trời (R1)

**Công thức:**

```
cat_tren_px = giá trị cột cat_tren_px                 (nếu có)
            = floor(cao_sau_xoay × ty_le_cat_tren)    (nếu chỉ có tỷ lệ)
ảnh_sau_cắt = ảnh[cat_tren_px : cao, 0 : rộng]
```

- **`floor` hay `round` phải giống code trên AI box.** Hãy mở code tiền xử lý của box để xem, rồi dùng đúng công thức đó. Để tránh nhầm, nên ghi luôn `cat_tren_px` (số nguyên) vào `videos.csv` cho mọi video.
- **Cắt sau khi đã chuyển sang RGB**, không cắt trên dữ liệu YUV. Lý do: với video yuv420 (gần như mọi video điện thoại), bộ lọc `crop` của ffmpeg mặc định **làm tròn tọa độ y xuống số chẵn**. Ví dụ y = 325 sẽ thành 324, lệch 1 hàng so với box. Hai cách đúng:
  - Trong ffmpeg: đặt `format=rgb24` **trước** `crop`. Hoặc dùng `crop=...:exact=1`.
  - Trong Python: giải mã ra mảng RGB rồi cắt bằng numpy: `frame[cat_tren_px:, :]`.
- Nếu box cũng resize (ví dụ về 1024×512) thì thứ tự trên box thường là **cắt rồi mới resize**. Tool chỉ cắt; code huấn luyện resize theo đúng thứ tự đó.

### 5.3. Lấy mẫu theo thời gian và tính giây (R2)

Lấy frame theo **thời gian**, không theo số thứ tự frame. Video điện thoại thường có tốc độ khung hình thay đổi (VFR). Khi đó "frame thứ 60" không nhất thiết là giây thứ 2.

**Cách làm đúng:**

```
khoảng = 1 / fps                      # 0.5 s với fps = 2
t_mục_tiêu = 0, 0.5, 1.0, 1.5, ...    # tính từ đầu video
với mỗi t_mục_tiêu: chọn frame có thời điểm gần t_mục_tiêu nhất
giây (đặt tên) = t_mục_tiêu
```

- Thời điểm frame = `(pts − start_time) × time_base`. Một số video có `start_time` khác 0 (ví dụ 0,033 s); phải trừ đi để frame đầu là giây 0.
- Bộ lọc `fps=2` của ffmpeg làm đúng việc chọn "frame gần nhất". Frame ra thứ k (đếm từ 0) ứng với giây `k / fps` tính từ frame đầu. Sai lệch tối đa nửa khoảng cách giữa hai frame gốc (khoảng 17 ms với video 30 fps), chấp nhận được.
- Thời điểm thật của frame được chọn ghi vào cột `pts` để truy vết.
- Kiểm tra: số frame trích ≈ `thời lượng × fps` (± 1). Lệch nhiều hơn → cảnh báo trong log.

### 5.4. Xoay ảnh

- Video quay bằng điện thoại thường có metadata xoay (90°, 180°). ffmpeg mặc định **tự xoay** theo metadata, nên ảnh ra đúng chiều. **Giữ mặc định này**, và ghi góc xoay vào log.
- Cắt phần trời **sau khi xoay** (phần trời là phía trên của ảnh đúng chiều).
- Video từ camera xe buýt thường không có metadata xoay. Nếu có video quay ngược, thêm cột `xoay` vào `videos.csv` để xoay thủ công; không tự đoán.

### 5.5. Lệnh ffmpeg tham khảo (bản tối thiểu, không có phát hiện đứng yên)

```powershell
ffmpeg -hide_banner -i "D:\video_goc\VID_005.mp4" `
  -vf "fps=2,format=rgb24,crop=iw:ih-324:0:324" `
  -start_number 0 "E:\vnroad\frames_all\VID_005\%06d.png"
```

- Chỉnh `324` theo `cat_tren_px` của video.
- Frame số k (từ 0) ↔ giây `k / 2`. Sau đó đổi tên `000251.png` → `VID_005_00125.5.png`.
- Bản tối thiểu này chưa ghi `pts` thật và chưa bỏ frame lúc đứng yên. Tool đầy đủ nên đọc frame qua pipe (mục 7).

---

## 6. Bỏ frame khi xe đứng yên

v2 mục 4: "khi xe đứng yên chỉ giữ 1 khung cho cả đoạn". Dừng đèn đỏ 60 giây sẽ cho 120 frame gần như giống hệt nhau; gán nhãn cả 120 là lãng phí.

### 6.1. Chế độ `diff` (mặc định, không cần GPS)

```
vùng_đo = 40% phía dưới ảnh sau cắt (mặt đường gần camera), thu nhỏ còn 160 px chiều rộng, ảnh xám
chuyen_dong(frame) = trung bình |vùng_đo(frame) − vùng_đo(frame giữ gần nhất)|   (thang 0–255)

nếu chuyen_dong < ngưỡng_đứng_yên (khởi đầu: 2.0):
    loại frame, ly_do_loai = dung_yen
ngược lại:
    giữ frame, cập nhật "frame giữ gần nhất"
```

- So với **frame được giữ gần nhất**, không so với frame liền trước. Như vậy xe bò chậm vẫn tích lũy đủ thay đổi để thỉnh thoảng giữ một frame.
- Frame đầu tiên của video luôn giữ.
- Chỉ đo nửa dưới vì phần trên ảnh hay có xe khác, người đi lại, làm xe đang đứng bị coi là đang chạy.
- **Ngưỡng tự chỉnh:** chạy trên một video có đoạn dừng đèn đỏ, in `chuyen_dong` theo thời gian, chọn ngưỡng nằm giữa mức "đứng yên" và mức "đang chạy chậm". Ghi ngưỡng đã chọn vào log.

### 6.2. Chế độ `gps` (khi `co_gps = có`)

Đứng yên khi tốc độ GPS < 2 km/h liên tục trên 3 giây. Đầu đoạn đứng yên giữ 1 frame, phần còn lại loại. Định dạng file GPS tùy thiết bị; tool chỉ cần một hàm đọc ra danh sách `(giây, tốc_độ)`.

### 6.3. Chế độ `off`

Giữ tất cả. Dùng khi cần trích đủ frame, ví dụ để tìm "khung rõ nhất" cho nhãn sự kiện video test.

---

## 7. Gợi ý cài đặt

**Cách khuyên dùng: ffmpeg giải mã, Python xử lý từng frame qua pipe.** Không cần thư viện giải mã riêng, xử lý được VFR và xoay, cắt chính xác trên RGB.

```python
# Phác thảo — không phải code hoàn chỉnh
info = ffprobe(file)                                  # rộng, cao (sau xoay), start_time, thời lượng
H, W = info.cao, info.rong
top = cat_tren_px(row, H)                             # mục 5.2
cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", file,
       "-vf", f"fps={fps},format=rgb24",              # cắt trong numpy cho chính xác
       "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
size = W * H * 3
k = 0
last_kept = None
while (buf := proc.stdout.read(size)) and len(buf) == size:
    frame = np.frombuffer(buf, np.uint8).reshape(H, W, 3)[top:]
    giay = k / fps
    name = f"{video_id}_{giay:07.1f}.png"
    score = motion(frame, last_kept)                  # mục 6.1
    keep = last_kept is None or score >= still_threshold
    if keep:
        save_png(out_dir / name, frame)               # Pillow hoặc cv2 (nhớ đổi RGB→BGR nếu dùng cv2)
        last_kept = frame
    write_row(name, video_id, giay, ..., keep, "" if keep else "dung_yen", score)
    k += 1
```

Ghi chú:
- **Kích thước sau xoay:** ffprobe báo kích thước trước xoay; nếu góc xoay là 90° hoặc 270° thì đổi chỗ rộng và cao trước khi tính `size`.
- **Ghi file an toàn:** ghi vào `ten.png.tmp` rồi đổi tên. Bị ngắt giữa chừng thì không để lại PNG hỏng.
- **Chạy lại:** thư mục video đã có và không bật `--overwrite` → bỏ qua video đó, in thông báo.
- **Nhiều video:** xử lý song song 2–4 video là đủ; ffmpeg đã dùng nhiều luồng.
- **Dung lượng:** PNG 1920×756 khoảng 2–3 MB/ảnh. 47 phút × 2 frame/giây ≈ 5.700 frame ≈ 12–17 GB trước khi loại frame đứng yên. Kiểm tra dung lượng trống trước khi chạy (`--dry-run`).
- **ffmpeg** có sẵn trên máy phát triển ở `E:\tools\LabelFlow\.tools\ffmpeg\ffmpeg.exe`. Cho phép chỉ định đường dẫn ffmpeg/ffprobe bằng tham số hoặc biến môi trường.

---

## 8. Kiểm thử bắt buộc trước khi dùng

| # | Kiểm thử | Đạt khi |
| --- | --- | --- |
| T1 | **Cắt khớp với box:** lấy 1 frame, cho qua code tiền xử lý của AI box và qua tool, so hai ảnh (trước bước resize) | Giống nhau từng pixel (hoặc chỉ khác do sai số giải mã, < 1 mức xám trung bình), **cùng kích thước** |
| T2 | Kích thước ảnh ra | `cao = cao_gốc − cat_tren_px`, `rộng = rộng_gốc` |
| T3 | Số frame | `≈ thời lượng × fps` (± 1) khi `--still-mode off` |
| T4 | Tên và thời điểm | Mở video bằng trình phát, tua tới giây ghi trong tên của 3 ảnh ngẫu nhiên: cùng cảnh |
| T5 | Video VFR (quay điện thoại) | T3 và T4 vẫn đạt |
| T6 | Video có `start_time` ≠ 0 | Ảnh đầu tiên tên `_00000.0` |
| T7 | Video quay dọc / có metadata xoay | Ảnh đúng chiều; phần bị cắt là phía trời |
| T8 | `cat_tren_px` lẻ (ví dụ 325) | Đúng 325 hàng bị cắt (không bị làm tròn về 324) |
| T9 | Đoạn dừng đèn đỏ | Chỉ còn 1–2 frame trong đoạn; đoạn xe chạy không bị mất frame |
| T10 | Chạy lại lần hai | Không ghi đè; `frames.csv` không bị nhân đôi dòng |
| T11 | Video gốc | Sau khi chạy, checksum video gốc không đổi |
| T12 | Đưa vào LabelFlow | **Import folder** được; `vnroad_build.py` nhận đúng `video_id` và tập |

---

## 9. Phần mở rộng (làm sau): các bộ lọc của v2 mục 4

Thêm dần vào tool, mỗi bộ lọc ghi lý do vào cột `ly_do_loai`. Ngưỡng là giá trị khởi đầu của v2, cần chỉnh trên dữ liệu thật.

| Thứ tự | Bộ lọc | Cách làm | Ngưỡng khởi đầu | `ly_do_loai` |
| --- | --- | --- | --- | --- |
| 1 | Ảnh mờ | Phương sai Laplacian trên nửa dưới ảnh | Tự đặt: gán tay 100 ảnh nét/mờ, chọn ngưỡng tách tốt nhất | `mo` |
| 2 | Phơi sáng sai | Độ sáng trung bình; tỷ lệ pixel cháy sáng | < 40 hoặc > 220 (thang 0–255); > 30% cháy | `toi` / `chay_sang` (ảnh tối gắn nhãn đêm, không xóa) |
| 3 | Trùng trong video | Perceptual hash so với frame đã giữ | Hamming ≤ 6 | `trung` |
| 4 | Trùng giữa video | Embedding DINOv2 hoặc CLIP | Cosine > 0,95 | `trung_video_khac` |
| 5 | Bố cục hỏng | Xem tay ảnh thu nhỏ | — | `bo_cuc` |

**Nguyên tắc:** chỉ loại ảnh **không dùng được**. Ảnh "khó" vẫn giữ: ngược sáng nhẹ, đường ướt, bóng cây, đông xe (v2 mục 4).

---

## 10. Sau khi trích xong

1. Chọn ảnh để gán (v2 mục 5): đợt thử 5 → 30 ảnh, vòng 1 khoảng 250 ảnh. Tối đa 15 ảnh mỗi video.
2. Chép ảnh đã chọn sang thư mục lô gán nhãn, **giữ nguyên tên**.
3. Làm mờ mặt người và biển số nếu gửi cho người gán bên ngoài (v2 mục 3.5). Giữ nguyên tên và kích thước ảnh.
4. Trong LabelFlow: **Import folder** → gán nhãn theo `Huong_dan_gan_nhan_bang_LabelFlow.md`.
