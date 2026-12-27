import os
import re
import csv
import json
import uuid
import threading
import urllib.request
from io import StringIO, BytesIO

import qrcode
from PIL import Image as PILImage

from kivy.app import App
from kivy.clock import Clock, mainthread
from kivy.utils import platform
from kivy.core.window import Window
from kivy.core.clipboard import Clipboard
from kivy.graphics import Color, RoundedRectangle
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.gridlayout import GridLayout
from kivy.uix.scrollview import ScrollView
from kivy.uix.label import Label
from kivy.uix.button import Button
from kivy.uix.textinput import TextInput
from kivy.uix.image import Image
from kivy.uix.filechooser import FileChooserIconView
from kivy.uix.popup import Popup

if platform == "android":
    from android.permissions import request_permissions, Permission
    request_permissions([
        Permission.CAMERA,
        Permission.READ_EXTERNAL_STORAGE,
        Permission.WRITE_EXTERNAL_STORAGE,
        Permission.READ_MEDIA_IMAGES
    ])

# Современная темная палитра
Window.clearcolor = (0.07, 0.08, 0.09, 1)


class ModernButton(Button):
    def __init__(self, bg_color=(0.16, 0.47, 1, 1), radius=12, **kwargs):
        super().__init__(**kwargs)
        self.background_normal = ""
        self.background_down = ""
        self.background_color = (0, 0, 0, 0)
        self.bg_color = bg_color
        self.radius = radius
        self.bold = True
        self.bind(pos=self.update_canvas, size=self.update_canvas)

    def set_color(self, color):
        self.bg_color = color
        self.update_canvas()

    def update_canvas(self, *args):
        self.canvas.before.clear()
        with self.canvas.before:
            Color(*self.bg_color)
            RoundedRectangle(pos=self.pos, size=self.size, radius=[self.radius])


class ModernInput(TextInput):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.background_normal = ""
        self.background_active = ""
        self.background_color = (0.14, 0.15, 0.18, 1)
        self.foreground_color = (1, 1, 1, 1)
        self.hint_text_color = (0.5, 0.52, 0.58, 1)
        self.cursor_color = (0.16, 0.47, 1, 1)
        self.padding = [14, 14]
        self.multiline = False


class InventoryQRApp(App):
    def build(self):
        self.title = "Инвентаризация QR"
        self.default_sheet_url = ""
        self.inventory_db = {}
        self.headers = []
        self.known_photos = set()
        self.watching_camera = False
        self.is_busy = False

        root = BoxLayout(orientation="vertical", padding=16, spacing=12)

        # --- ВЕРХНЯЯ ПАНЕЛЬ ВКЛАДОК ---
        nav_bar = GridLayout(cols=3, size_hint_y=None, height="46dp", spacing=8)
        self.btn_tab_scan = ModernButton(text="Сканер", bg_color=(0.16, 0.47, 1, 1))
        self.btn_tab_gen = ModernButton(text="Создать QR", bg_color=(0.16, 0.17, 0.2, 1))
        self.btn_tab_db = ModernButton(text="База Google", bg_color=(0.16, 0.17, 0.2, 1))

        self.btn_tab_scan.bind(on_release=lambda x: self.switch_screen("scan"))
        self.btn_tab_gen.bind(on_release=lambda x: self.switch_screen("gen"))
        self.btn_tab_db.bind(on_release=lambda x: self.switch_screen("db"))

        nav_bar.add_widget(self.btn_tab_scan)
        nav_bar.add_widget(self.btn_tab_gen)
        nav_bar.add_widget(self.btn_tab_db)
        root.add_widget(nav_bar)

        # Контейнер для экранов
        self.screen_container = BoxLayout(orientation="vertical")
        root.add_widget(self.screen_container)

        # Инициализация всех 3 экранов
        self.screen_scan = self.build_scan_screen()
        self.screen_gen = self.build_gen_screen()
        self.screen_db = self.build_db_screen()

        self.switch_screen("scan")

        # Проверка новых фото раз в 1 секунду (только когда запущена камера)
        Clock.schedule_interval(self.check_new_camera_photo, 1.0)
        return root

    def switch_screen(self, name):
        self.screen_container.clear_widgets()
        active_color = (0.16, 0.47, 1, 1)
        inactive_color = (0.16, 0.17, 0.2, 1)

        self.btn_tab_scan.set_color(active_color if name == "scan" else inactive_color)
        self.btn_tab_gen.set_color(active_color if name == "gen" else inactive_color)
        self.btn_tab_db.set_color(active_color if name == "db" else inactive_color)

        if name == "scan":
            self.screen_container.add_widget(self.screen_scan)
        elif name == "gen":
            self.screen_container.add_widget(self.screen_gen)
        elif name == "db":
            self.screen_container.add_widget(self.screen_db)

    # ================= ЭКРАН 1: СКАНЕР =================
    def build_scan_screen(self):
        layout = BoxLayout(orientation="vertical", spacing=12)

        hint = Label(
            text="Сделайте фото QR-кода камерой или выберите готовый снимок из галереи.",
            size_hint_y=None,
            height="48dp",
            color=(0.75, 0.78, 0.82, 1),
            halign="left",
            valign="middle"
        )
        hint.bind(size=lambda s, w: setattr(s, "text_size", (w[0], None)))
        layout.add_widget(hint)

        # Поле ручного ввода + Найти
        manual_box = BoxLayout(size_hint_y=None, height="48dp", spacing=8)
        self.manual_input = ModernInput(hint_text="Номер или Номер|Ссылка...")
        btn_find = ModernButton(text="Найти", size_hint_x=0.32, bg_color=(0.16, 0.47, 1, 1))
        btn_find.bind(on_release=lambda x: self.handle_qr_payload(self.manual_input.text.strip()))

        manual_box.add_widget(self.manual_input)
        manual_box.add_widget(btn_find)
        layout.add_widget(manual_box)

        # Прокручиваемая область вывода результата
        scroll = ScrollView()
        self.result_label = Label(
            text="Готово к работе.\nНажмите «Открыть камеру» внизу экрана.",
            halign="left",
            valign="top",
            markup=True,
            size_hint_y=None,
            color=(0.95, 0.95, 0.97, 1)
        )
        self.result_label.bind(
            width=lambda s, w: setattr(s, "text_size", (w, None)),
            texture_size=lambda s, t: setattr(s, "height", max(t[1], 100))
        )
        scroll.add_widget(self.result_label)
        layout.add_widget(scroll)

        # Второстепенные кнопки
        sub_btns = GridLayout(cols=2, size_hint_y=None, height="48dp", spacing=10)
        btn_photo = ModernButton(text="Выбрать файл", bg_color=(0.2, 0.22, 0.26, 1))
        btn_photo.bind(on_release=self.open_file_chooser)

        btn_paste = ModernButton(text="Из буфера", bg_color=(0.2, 0.22, 0.26, 1))
        btn_paste.bind(on_release=self.paste_qr_data)

        sub_btns.add_widget(btn_photo)
        sub_btns.add_widget(btn_paste)
        layout.add_widget(sub_btns)

        # Главная кнопка камеры под большой палец
        btn_cam = ModernButton(
            text="ОТКРЫТЬ КАМЕРУ",
            size_hint_y=None,
            height="56dp",
            bg_color=(0.0, 0.72, 0.38, 1)
        )
        btn_cam.bind(on_release=self.launch_system_camera)
        layout.add_widget(btn_cam)

        return layout

    # ================= ЭКРАН 2: СОЗДАНИЕ QR =================
    def build_gen_screen(self):
        layout = BoxLayout(orientation="vertical", spacing=12)

        self.inv_input = ModernInput(hint_text="Инвентарный номер (например: 4101220003)", size_hint_y=None, height="48dp")
        layout.add_widget(self.inv_input)

        self.gen_url_input = ModernInput(hint_text="Ссылка на Google Таблицу (необязательно)", size_hint_y=None, height="48dp")
        layout.add_widget(self.gen_url_input)

        btn_create = ModernButton(
            text="Сгенерировать QR-код",
            size_hint_y=None,
            height="50dp",
            bg_color=(0.16, 0.47, 1, 1)
        )
        btn_create.bind(on_release=self.generate_qr)
        layout.add_widget(btn_create)

        self.qr_preview = Image()
        layout.add_widget(self.qr_preview)

        self.gen_status = Label(text="", size_hint_y=None, height="45dp", halign="center")
        self.gen_status.bind(size=lambda s, w: setattr(s, "text_size", (w[0], None)))
        layout.add_widget(self.gen_status)

        return layout

    # ================= ЭКРАН 3: БАЗА GOOGLE =================
    def build_db_screen(self):
        layout = BoxLayout(orientation="vertical", spacing=12)

        lbl = Label(
            text="Резервная ссылка на Google Таблицу (используется, если в QR-коде нет своей ссылки):",
            size_hint_y=None,
            height="50dp",
            halign="left"
        )
        lbl.bind(size=lambda s, w: setattr(s, "text_size", (w[0], None)))
        layout.add_widget(lbl)

        self.url_input = ModernInput(
            text=self.default_sheet_url,
            hint_text="https://docs.google.com/spreadsheets/d/...",
            size_hint_y=None,
            height="48dp"
        )
        layout.add_widget(self.url_input)

        btn_sync = ModernButton(
            text="Загрузить базу вручную",
            size_hint_y=None,
            height="50dp",
            bg_color=(0.0, 0.72, 0.38, 1)
        )
        btn_sync.bind(on_release=lambda x: self.start_sheet_sync(self.url_input.text.strip(), None))
        layout.add_widget(btn_sync)

        self.db_status = Label(text="База не загружена (0 записей)", halign="left", valign="top")
        self.db_status.bind(size=lambda s, w: setattr(s, "text_size", (w[0], None)))
        layout.add_widget(self.db_status)

        return layout

    # ================= ЛОГИКА КАМЕРЫ И ФАЙЛОВ =================
    def get_camera_dirs(self):
        possible_dirs = [
            "/storage/emulated/0/DCIM/Camera",
            "/storage/emulated/0/DCIM",
            "/storage/emulated/0/Pictures"
        ]
        return [d for d in possible_dirs if os.path.exists(d)]

    def get_all_photos(self):
        files = {}
        for folder in self.get_camera_dirs():
            try:
                for f in os.listdir(folder):
                    if f.startswith(".") or not f.lower().endswith((".jpg", ".jpeg", ".png")):
                        continue
                    full_path = os.path.join(folder, f)
                    if os.path.isfile(full_path):
                        files[full_path] = os.path.getmtime(full_path)
            except Exception:
                pass
        return files

    def launch_system_camera(self, instance):
        self.known_photos = set(self.get_all_photos().keys())
        self.watching_camera = True
        self.set_result("[color=4FC3F7]Камера открывается...[/color]\nСделайте фото QR-кода и вернитесь в приложение — снимок подхватится автоматически.")

        if platform == "android":
            try:
                from jnius import autoclass
                PythonActivity = autoclass("org.kivy.android.PythonActivity")
                Intent = autoclass("android.content.Intent")
                MediaStore = autoclass("android.provider.MediaStore")

                intent = Intent(MediaStore.INTENT_ACTION_STILL_IMAGE_CAMERA)
                PythonActivity.mActivity.startActivity(intent)
            except Exception as e:
                self.set_result(
                    f"[color=FF8A65]Не удалось вызвать камеру напрямую ({e}).[/color]\n"
                    f"Просто сверните приложение, сделайте фото стандартной камерой и вернитесь сюда!"
                )

    def check_new_camera_photo(self, dt):
        if not self.watching_camera or self.is_busy:
            return

        current_photos = self.get_all_photos()
        new_paths = set(current_photos.keys()) - self.known_photos

        if new_paths:
            newest_photo = max(new_paths, key=lambda p: current_photos[p])
            if os.path.getsize(newest_photo) > 10240:
                self.watching_camera = False
                self.known_photos = set(current_photos.keys())
                self.process_image_file(newest_photo)

    def open_file_chooser(self, instance):
        start_path = "/storage/emulated/0/DCIM/Camera" if os.path.exists("/storage/emulated/0/DCIM/Camera") else "/storage/emulated/0"
        chooser = FileChooserIconView(path=start_path, filters=["*.png", "*.jpg", "*.jpeg"])
        popup_layout = BoxLayout(orientation="vertical", spacing=8, padding=8)
        popup_layout.add_widget(chooser)

        btn_select = ModernButton(text="Распознать QR на фото", size_hint_y=None, height="50dp", bg_color=(0.0, 0.72, 0.38, 1))
        popup_layout.add_widget(btn_select)

        popup = Popup(title="Выберите файл с QR-кодом", content=popup_layout, size_hint=(0.94, 0.9))

        def on_select(btn):
            if chooser.selection:
                popup.dismiss()
                self.process_image_file(chooser.selection[0])

        btn_select.bind(on_release=on_select)
        popup.open()

    # ================= ОПТИМИЗИРОВАННОЕ РАСПОЗНАВАНИЕ В ФОНЕ =================
    def compress_image_for_qr(self, file_path):
        """Сжимает фото с камеры до 1000px, чтобы распознавание шло за доли секунды."""
        with PILImage.open(file_path) as img:
            img = img.convert("RGB")
            max_side = 1000
            if max(img.size) > max_side:
                img.thumbnail((max_side, max_side), PILImage.Resampling.LANCZOS)
            buf = BytesIO()
            img.save(buf, format="JPEG", quality=85)
            return buf.getvalue()

    def process_image_file(self, file_path):
        if self.is_busy:
            return
        self.is_busy = True
        self.set_result(f"[color=4FC3F7]Обработка снимка:[/color] {os.path.basename(file_path)}...")

        def worker():
            try:
                compressed_bytes = self.compress_image_for_qr(file_path)
                qr_data = self.send_bytes_to_qr_api(compressed_bytes, "qr.jpg")
                self.on_qr_decoded(qr_data, None)
            except Exception as e:
                self.on_qr_decoded(None, str(e))

        threading.Thread(target=worker, daemon=True).start()

    def send_bytes_to_qr_api(self, file_data, filename):
        boundary = uuid.uuid4().hex
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: image/jpeg\r\n\r\n"
        ).encode("utf-8") + file_data + f"\r\n--{boundary}--\r\n".encode("utf-8")

        req = urllib.request.Request(
            "https://api.qrserver.com/v1/read-qr-code/",
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            result = json.loads(resp.read().decode("utf-8"))

        return result[0]["symbol"][0].get("data")

    @mainthread
    def on_qr_decoded(self, qr_data, error):
        self.is_busy = False
        if error:
            self.set_result(f"[color=FF5252]Ошибка распознавания:[/color]\n{error}")
            return
        if not qr_data:
            self.set_result("[color=FF5252]QR-код на фото не найден.[/color]\nПопробуйте сфотографировать ближе и при хорошем освещении.")
            return

        self.manual_input.text = qr_data.strip()
        self.handle_qr_payload(qr_data.strip())

    def paste_qr_data(self, instance):
        clip_text = Clipboard.paste().strip()
        if clip_text:
            self.manual_input.text = clip_text
            self.handle_qr_payload(clip_text)
        else:
            self.set_result("[color=FF8A65]Буфер обмена пуст.[/color]")

    # ================= РАЗБОР ДАННЫХ И ПОИСК В ТАБЛИЦЕ =================
    def normalize_google_url(self, url):
        match = re.search(r"docs\.google\.com/spreadsheets/d/([a-zA-Z0-9-_]+)", url)
        if match:
            sheet_id = match.group(1)
            return f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv"
        return url

    def handle_qr_payload(self, payload):
        if not payload:
            self.set_result("[color=FF8A65]Введите или отсканируйте данные.[/color]")
            return

        inv_number = payload
        qr_url = ""

        if "|" in payload:
            parts = payload.split("|", 1)
            inv_number = parts[0].strip()
            qr_url = parts[1].strip()
        elif "\n" in payload:
            parts = payload.split("\n", 1)
            inv_number = parts[0].strip()
            qr_url = parts[1].strip()

        target_url = qr_url if qr_url.startswith("http") else self.url_input.text.strip()

        if qr_url.startswith("http"):
            self.start_sheet_sync(qr_url, inv_number)
        elif self.inventory_db:
            self.search_in_loaded_db(inv_number)
        elif target_url:
            self.start_sheet_sync(target_url, inv_number)
        else:
            self.set_result(
                f"[b]Распознан номер:[/b] {inv_number}\n"
                f"[color=FF5252]В QR-коде нет ссылки на таблицу, а резервная база не указана.[/color]"
            )

    def start_sheet_sync(self, url, inv_number_to_find):
        if self.is_busy:
            return
        self.is_busy = True
        msg = f"[color=4FC3F7]Загрузка Google Таблицы и поиск № {inv_number_to_find}...[/color]" if inv_number_to_find else "[color=4FC3F7]Синхронизация таблицы...[/color]"
        self.set_result(msg)
        self.db_status.text = "Загрузка данных из Google..."

        def worker():
            csv_url = self.normalize_google_url(url)
            try:
                req = urllib.request.Request(csv_url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=15) as response:
                    csv_text = response.read().decode("utf-8")

                if "<html" in csv_text.lower()[:300]:
                    raise ValueError("Нет доступа к таблице! Откройте доступ по ссылке (режим «Читатель»).")

                reader = csv.reader(StringIO(csv_text))
                rows = list(reader)

                if len(rows) < 2:
                    raise ValueError("Таблица пуста или содержит только заголовки.")

                headers = rows[0]
                new_db = {}
                for row in rows[1:]:
                    if row and row[0].strip():
                        new_db[row[0].strip()] = row

                self.on_sheet_loaded(True, csv_url, headers, new_db, inv_number_to_find, None)
            except Exception as e:
                self.on_sheet_loaded(False, csv_url, [], {}, inv_number_to_find, str(e))

        threading.Thread(target=worker, daemon=True).start()

    @mainthread
    def on_sheet_loaded(self, success, csv_url, headers, new_db, inv_number_to_find, error):
        self.is_busy = False
        if not success:
            self.db_status.text = f"Ошибка загрузки: {error}"
            self.set_result(f"[color=FF5252]Ошибка загрузки таблицы:[/color]\n{error}")
            return

        self.headers = headers
        self.inventory_db = new_db
        self.default_sheet_url = csv_url
        self.url_input.text = csv_url
        self.db_status.text = f"[color=00E676]База загружена! Записей: {len(self.inventory_db)}[/color]"
        self.db_status.markup = True

        if inv_number_to_find:
            self.search_in_loaded_db(inv_number_to_find)
        else:
            self.set_result(f"[color=00E676]✔ База успешно обновлена ({len(self.inventory_db)} записей).[/color]")

    def search_in_loaded_db(self, inv_number):
        if inv_number in self.inventory_db:
            row = self.inventory_db[inv_number]
            lines = [f"[color=00E676][b]✔ НАЙДЕН ОБЪЕКТ (№ {inv_number})[/b][/color]\n"]
            for idx, val in enumerate(row):
                col_name = self.headers[idx] if idx < len(self.headers) else f"Поле {idx + 1}"
                lines.append(f"[b]{col_name}:[/b] {val}")
            self.set_result("\n".join(lines))
        else:
            self.set_result(f"[color=FF5252]✖ Инвентарный номер «{inv_number}» не найден в таблице.[/color]\nВсего записей в базе: {len(self.inventory_db)}")

    def set_result(self, text):
        self.result_label.text = text

    # ================= ГЕНЕРАЦИЯ QR =================
    def generate_qr(self, instance):
        inv_num = self.inv_input.text.strip()
        sheet_link = self.gen_url_input.text.strip() or self.url_input.text.strip()

        if not inv_num:
            self.gen_status.text = "Введите инвентарный номер!"
            return

        qr_content = f"{inv_num}|{sheet_link}" if sheet_link else inv_num

        qr = qrcode.QRCode(version=1, box_size=10, border=4)
        qr.add_data(qr_content)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")

        save_dir = "/storage/emulated/0/Download" if platform == "android" else "."
        os.makedirs(save_dir, exist_ok=True)
        file_name = os.path.join(save_dir, f"qr_{inv_num}.png")
        img.save(file_name)

        self.qr_preview.source = file_name
        self.qr_preview.reload()
        self.gen_status.text = f"Сохранено: Download/qr_{inv_num}.png"


if __name__ == "__main__":
    InventoryQRApp().run()
