<!--
Viết tên và nội dung PR bằng tiếng Việt. Ví dụ tên: feat(inference): kết nối model AI theo tên đã chọn
Khi squash merge, đổi tên commit sang tiếng Anh.
Viết câu ngắn. Mỗi câu nói một ý. Dùng danh sách số khi có hơn 3 ý.
-->

## Tóm tắt

<!-- PR thay đổi gì? Vì sao? Ghi "Closes #4" khi PR làm xong issue. Ghi "Refs #3" khi PR chưa làm xong. -->

Closes #

## Thay đổi

| Phần | Thay đổi |
|---|---|
|  |  |

## Kết quả kiểm tra

<!--
Ghi một dòng cho mỗi AC của issue. Cột "Trạng thái" dùng một trong ba giá trị:
Đã kiểm tra: đã chạy và có kết quả.
Suy luận: chưa chạy, chỉ dựa vào code.
Chưa kiểm tra: ghi lý do trong cột "Kết quả".
-->

| Nội dung | Lệnh hoặc cách thử | Trạng thái | Kết quả |
|---|---|---|---|
| Hook và test | `uv run pre-commit run --all-files` và `uv run pytest` trong `backend/` |  |  |
| AC 1 |  |  |  |

## Cấu hình và dữ liệu

<!-- Khi có thay đổi, ghi rõ đã đổi gì. Nếu đổi model, prompt, bảng thuật ngữ hoặc ngưỡng, ghi thêm kết quả cache hoặc hiệu chỉnh nào không còn dùng được. -->

| Mục | Có thay đổi? | Chi tiết |
|---|---|---|
| Model, prompt, bảng thuật ngữ hoặc ngưỡng | Không |  |
| Cấu trúc dữ liệu hoặc cột | Không |  |

## Rủi ro và cách hoàn tác

| Rủi ro | Ảnh hưởng | Cách hoàn tác |
|---|---|---|
|  |  | Revert squash commit |
