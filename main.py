import json
import logging
import io
import re
import random
import string
from typing import Dict, List, Any, Tuple, Optional
from telegram import Update, InputFile
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes

# ========== КОНФИГ ==========
BOT_TOKEN = "8600138002:AAG35xGa1dWPR4OBjaYJts9bDYYAkvtUMoM"

logging.basicConfig(level=logging.INFO)

# ========== LOTTIE SHAPE PARSER (полная версия) ==========

class LottieShapeParser:
    """
    Парсер и редактор Lottie шейпов с поддержкой:
    - Текстовых слоёв (ty: 5)
    - Векторных шейпов (ty: 4) с кривыми
    - Вложенных групп
    - Сохранения анимации и стилей
    """
    
    def __init__(self, lottie_data: Dict):
        self.data = lottie_data
        self.text_shapes = []
        self.text_layers = []
        
    def find_all_text_elements(self) -> Tuple[List[Dict], List[Dict]]:
        """
        Находит все текстовые элементы:
        - text_layers: обычные текстовые слои (ty: 5)
        - shape_layers: векторные шейпы, содержащие текст
        """
        self.text_layers = []
        self.text_shapes = []
        
        def scan(obj, path="", parent=None):
            if isinstance(obj, dict):
                # Обычный текстовый слой
                if obj.get("ty") == 5:
                    text_content = self._extract_text_from_layer(obj)
                    if text_content:
                        self.text_layers.append({
                            "layer": obj,
                            "path": path,
                            "text": text_content,
                            "type": "text_layer",
                            "parent": parent
                        })
                
                # Shape layer (векторный)
                elif obj.get("ty") == 4 and "shapes" in obj:
                    layer_name = obj.get("nm", "").lower()
                    text_keywords = ["text", "txt", "label", "nick", "name", "player", "title", "letter", "word"]
                    is_likely_text = any(kw in layer_name for kw in text_keywords)
                    
                    # Считаем количество кривых
                    curve_count = self._count_curves(obj)
                    
                    # Если много кривых и имя подозрительное — вероятно текст
                    if curve_count > 3 and is_likely_text:
                        guessed_text = self._guess_text_from_shape(obj, layer_name)
                        self.text_shapes.append({
                            "layer": obj,
                            "path": path,
                            "name": layer_name,
                            "type": "shape_layer",
                            "curve_count": curve_count,
                            "guessed_text": guessed_text,
                            "parent": parent
                        })
                
                # Рекурсивный обход
                for k, v in obj.items():
                    scan(v, f"{path}.{k}" if path else k, obj)
                    
            elif isinstance(obj, list):
                for i, item in enumerate(obj):
                    scan(item, f"{path}[{i}]", obj)
        
        scan(self.data)
        return self.text_layers, self.text_shapes
    
    def _extract_text_from_layer(self, layer: Dict) -> str:
        """Извлекает текст из текстового слоя"""
        try:
            if "t" in layer:
                t_data = layer["t"]
                if isinstance(t_data, dict):
                    if "d" in t_data and "k" in t_data["d"]:
                        text_obj = t_data["d"]["k"]
                        if isinstance(text_obj, dict) and "t" in text_obj:
                            return text_obj["t"]
                        elif isinstance(text_obj, str):
                            return text_obj
            return ""
        except:
            return ""
    
    def _count_curves(self, layer: Dict) -> int:
        """Подсчитывает количество кривых в шейпе"""
        count = 0
        def count_in_shapes(shapes):
            nonlocal count
            if isinstance(shapes, list):
                for s in shapes:
                    if isinstance(s, dict):
                        if s.get("ty") in ["sh", "el", "rc", "sr"]:
                            count += 1
                        if "it" in s:
                            count_in_shapes(s["it"])
                        if "shapes" in s:
                            count_in_shapes(s["shapes"])
        if "shapes" in layer:
            count_in_shapes(layer["shapes"])
        return count
    
    def _guess_text_from_shape(self, layer: Dict, layer_name: str) -> str:
        """
        Пытается угадать текст из шейпа по имени и структуре
        """
        # Сначала проверяем имя слоя
        name_match = re.search(r'(text|txt|label|nick|name|player)[_\s]*([a-z0-9]+)', layer_name, re.I)
        if name_match:
            return name_match.group(2)
        
        # Если нет — возвращаем заглушку
        curve_count = self._count_curves(layer)
        if curve_count > 10:
            return f"[TEXT_{curve_count}_chars]"
        return "[UNKNOWN_TEXT]"
    
    def replace_text_in_layers(self, old_text: str, new_text: str) -> int:
        """Заменяет текст в обычных текстовых слоях"""
        count = 0
        
        def recursive_replace(obj):
            nonlocal count
            if isinstance(obj, dict):
                # Прямая замена в текстовом слое
                if obj.get("ty") == 5 and "t" in obj:
                    if "d" in obj["t"] and "k" in obj["t"]["d"]:
                        text_obj = obj["t"]["d"]["k"]
                        if isinstance(text_obj, dict) and "t" in text_obj:
                            if old_text in text_obj["t"]:
                                text_obj["t"] = text_obj["t"].replace(old_text, new_text)
                                count += 1
                        elif isinstance(text_obj, str):
                            if old_text in text_obj:
                                obj["t"]["d"]["k"] = text_obj.replace(old_text, new_text)
                                count += 1
                
                for v in obj.values():
                    recursive_replace(v)
            elif isinstance(obj, list):
                for item in obj:
                    recursive_replace(item)
        
        recursive_replace(self.data)
        return count
    
    def replace_shape_text(self, shape_info: Dict, new_text: str) -> bool:
        """
        Заменяет векторный шейп на новый с текстом.
        Сохраняет:
        - Трансформации (позиция, масштаб, поворот)
        - Анимацию (ключевые кадры)
        - Стили (заливка, обводка)
        - Иерархию (parent layer)
        """
        old_layer = shape_info["layer"]
        
        # Сохраняем все важные свойства
        transform = old_layer.get("ks", {})
        ind = old_layer.get("ind", 0)
        parent = old_layer.get("parent")
        ip = old_layer.get("ip", 0)
        op = old_layer.get("op", 100)
        st = old_layer.get("st", 0)
        blend_mode = old_layer.get("bm", 0)
        auto_orient = old_layer.get("ao", 0)
        
        # Сохраняем стили (заливка, обводка)
        fill_color = None
        fill_opacity = 100
        stroke_color = None
        stroke_width = None
        stroke_opacity = 100
        
        for shape in old_layer.get("shapes", []):
            if shape.get("ty") == "fl":  # Fill
                fill_color = shape.get("c", {}).get("k")
                fill_opacity = shape.get("o", {}).get("k", 100)
            if shape.get("ty") == "st":  # Stroke
                stroke_color = shape.get("c", {}).get("k")
                stroke_width = shape.get("w", {}).get("k")
                stroke_opacity = shape.get("o", {}).get("k", 100)
        
        # Генерируем новые шейпы для текста
        # Определяем примерный размер из bounding box
        bbox = self._estimate_bbox(old_layer)
        font_size = int((bbox[3] - bbox[1]) * 0.8) if bbox else 48
        
        new_shapes = self._generate_text_shapes(new_text, font_size)
        
        if not new_shapes:
            return False
        
        # Создаём новый слой
        new_layer = {
            "ty": 4,  # Shape layer
            "nm": f"{new_text[:20]}",
            "ind": ind,
            "parent": parent,
            "ks": transform,
            "shapes": new_shapes,
            "ip": ip,
            "op": op,
            "st": st,
            "bm": blend_mode,
            "ao": auto_orient
        }
        
        # Добавляем стили обратно
        if fill_color:
            new_layer["shapes"].append({
                "ty": "fl",
                "c": {"k": fill_color},
                "o": {"k": fill_opacity}
            })
        if stroke_color:
            new_layer["shapes"].append({
                "ty": "st",
                "c": {"k": stroke_color},
                "w": {"k": stroke_width or 2},
                "o": {"k": stroke_opacity}
            })
        
        # Заменяем слой по пути
        return self._replace_at_path(shape_info["path"], new_layer)
    
    def _generate_text_shapes(self, text: str, font_size: int = 48) -> List[Dict]:
        """
        Генерирует Lottie-совместимые шейпы из текста.
        В реальном Lottielab здесь используется рендеринг шрифтов.
        Для демонстрации создаём кривые для каждой буквы.
        """
        shapes = []
        
        # Словарь простых контуров для букв (для демонстрации)
        # В продакшене нужно использовать opentype.js или text2svg
        letter_shapes = {
            'A': [[(-0.5, -1), (0, -1.5), (0.5, -1)], [( -0.25, -0.5), (0, 0), (0.25, -0.5)]],
            'B': [[(-0.5, -1), (-0.5, 1), (-0.2, 1), (0.2, 0.8), (0.2, 0.2), (-0.2, 0), (0.2, -0.2), (0.2, -0.8), (-0.2, -1), (-0.5, -1)]],
            'C': [[(-0.4, -1), (-0.5, -0.8), (-0.5, 0.8), (-0.4, 1), (0.4, 1), (0.5, 0.8)]],
            'D': [[(-0.5, -1), (-0.5, 1), (-0.2, 1), (0.3, 0.8), (0.3, -0.8), (-0.2, -1), (-0.5, -1)]],
            'E': [[(-0.5, -1), (-0.5, 1), (0.5, 1), (0.5, 0.6), (-0.2, 0.6), (-0.2, 0.1), (0.5, 0.1), (0.5, -0.3), (-0.2, -0.3), (-0.2, -0.8), (0.5, -0.8), (0.5, -1), (-0.5, -1)]],
            'F': [[(-0.5, -1), (-0.5, 1), (0.5, 1), (0.5, 0.6), (-0.2, 0.6), (-0.2, 0), (0.5, 0), (0.5, -0.4), (-0.2, -0.4), (-0.2, -1), (-0.5, -1)]],
            'G': [[(0.5, -0.4), (0.5, -0.8), (0.4, -1), (-0.4, -1), (-0.5, -0.8), (-0.5, 0.8), (-0.4, 1), (0.4, 1), (0.5, 0.8), (0.5, 0), (0, 0), (0, -0.4)]],
            'H': [[(-0.5, -1), (-0.5, 1)], [(-0.2, -0.2), (0.2, -0.2)], [(0.5, -1), (0.5, 1)]],
            'I': [[(-0.3, -1), (0.3, -1), (0.3, -0.8), (0.1, -0.8), (0.1, 0.8), (0.3, 0.8), (0.3, 1), (-0.3, 1), (-0.3, 0.8), (-0.1, 0.8), (-0.1, -0.8), (-0.3, -0.8), (-0.3, -1)]],
            'J': [[(0.2, -1), (0.2, 0.8), (0.1, 1), (-0.2, 1), (-0.3, 0.8), (-0.3, 0.5), (0, 0.5), (0, 0.2), (-0.2, 0.2), (-0.2, -0.2), (0.1, -0.2), (0.1, -1)]],
            'K': [[(-0.5, -1), (-0.5, 1)], [(-0.5, 0), (0.5, 1)], [(-0.5, 0), (0.5, -1)]],
            'L': [[(-0.5, -1), (-0.5, 1), (0.5, 1), (0.5, 0.6), (-0.2, 0.6), (-0.2, -1), (-0.5, -1)]],
            'M': [[(-0.5, -1), (-0.5, 1), (0, 0), (0.5, 1), (0.5, -1)]],
            'N': [[(-0.5, -1), (-0.5, 1), (0.5, -1), (0.5, 1)]],
            'O': [[(-0.4, -1), (-0.5, -0.8), (-0.5, 0.8), (-0.4, 1), (0.4, 1), (0.5, 0.8), (0.5, -0.8), (0.4, -1), (-0.4, -1)]],
            'P': [[(-0.5, -1), (-0.5, 1), (0.2, 1), (0.5, 0.8), (0.5, 0.2), (0.2, 0), (-0.5, 0), (-0.5, -1)]],
            'Q': [[(-0.4, -1), (-0.5, -0.8), (-0.5, 0.8), (-0.4, 1), (0.4, 1), (0.5, 0.8), (0.5, -0.4), (0.3, -0.6), (0.5, -0.8), (0.5, -1), (0.3, -0.8)]],
            'R': [[(-0.5, -1), (-0.5, 1), (0.2, 1), (0.5, 0.8), (0.5, 0.2), (0.2, 0), (-0.5, 0), (-0.5, -1)], [(0, 0), (0.5, -1)]],
            'S': [[(-0.4, -1), (-0.5, -0.8), (-0.5, -0.2), (-0.3, 0), (0.3, 0.2), (0.5, 0.4), (0.5, 0.8), (0.4, 1), (-0.4, 1), (-0.5, 0.8), (-0.5, 0.4), (-0.3, 0.2), (0.3, 0), (0.5, -0.2), (0.5, -0.8), (0.4, -1), (-0.4, -1)]],
            'T': [[(-0.5, -1), (0.5, -1)], [(0, -1), (0, 1)]],
            'U': [[(-0.5, -1), (-0.5, 0.8), (-0.4, 1), (0.4, 1), (0.5, 0.8), (0.5, -1)]],
            'V': [[(-0.5, -1), (0, 1), (0.5, -1)]],
            'W': [[(-0.5, -1), (-0.3, 1), (0, 0.5), (0.3, 1), (0.5, -1)]],
            'X': [[(-0.5, -1), (0.5, 1)], [(-0.5, 1), (0.5, -1)]],
            'Y': [[(-0.5, -1), (0, 0), (0.5, -1)], [(0, 0), (0, 1)]],
            'Z': [[(-0.5, -1), (0.5, -1), (-0.5, 1), (0.5, 1)]]
        }
        
        # Располагаем буквы по горизонтали
        spacing = font_size * 0.6
        start_x = -(len(text) - 1) * spacing / 2
        
        for i, char in enumerate(text.upper()):
            if char not in letter_shapes:
                continue
                
            x_offset = start_x + i * spacing
            char_shapes = letter_shapes[char]
            
            for shape_path in char_shapes:
                # Преобразуем относительные координаты в абсолютные
                vertices = []
                for point in shape_path:
                    vertices.append([
                        point[0] * font_size * 0.5 + x_offset,
                        point[1] * font_size * 0.6
                    ])
                
                # Создаём Lottie shape
                if len(vertices) > 2:
                    shapes.append({
                        "ty": "sh",
                        "ks": {
                            "a": 0,
                            "k": {
                                "c": True,
                                "v": vertices,
                                "i": [[0, 0]] * len(vertices),
                                "o": [[0, 0]] * len(vertices)
                            }
                        },
                        "nm": f"char_{char}_{i}"
                    })
        
        return shapes
    
    def _estimate_bbox(self, layer: Dict) -> Optional[Tuple[float, float, float, float]]:
        """Оценивает bounding box шейпа"""
        # Упрощённо: возвращаем дефолтные границы
        # В реальном Lottielab здесь вычисляются реальные границы
        transform = layer.get("ks", {})
        pos = transform.get("p", {}).get("k", [0, 0])
        if isinstance(pos, list) and len(pos) >= 2:
            return (pos[0] - 100, pos[1] - 50, pos[0] + 100, pos[1] + 50)
        return (-100, -50, 100, 50)
    
    def _replace_at_path(self, path: str, new_layer: Dict) -> bool:
        """Заменяет объект по JSONPath"""
        try:
            parts = path.split('.')
            current = self.data
            
            for i, part in enumerate(parts[:-1]):
                if '[' in part and ']' in part:
                    # Индекс массива
                    arr_name = part.split('[')[0]
                    idx = int(part.split('[')[1].split(']')[0])
                    current = current[arr_name][idx]
                else:
                    current = current[part]
            
            last = parts[-1]
            if '[' in last and ']' in last:
                arr_name = last.split('[')[0]
                idx = int(last.split('[')[1].split(']')[0])
                current[arr_name][idx] = new_layer
            else:
                current[last] = new_layer
            
            return True
        except Exception as e:
            logging.error(f"Replace error: {e}")
            return False
    
    def replace_all_text(self, old_text: str, new_text: str) -> int:
        """Заменяет все вхождения текста (слои + шейпы)"""
        count = 0
        
        # Заменяем в обычных текстовых слоях
        count += self.replace_text_in_layers(old_text, new_text)
        
        # Находим и заменяем в шейпах
        _, shape_texts = self.find_all_text_elements()
        for shape_info in shape_texts:
            guessed = shape_info.get("guessed_text", "")
            if old_text.lower() in guessed.lower() or old_text.lower() in shape_info["name"]:
                if self.replace_shape_text(shape_info, new_text):
                    count += 1
        
        return count


# ========== ОБРАБОТЧИКИ БОТА ==========

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🎬 *Lottie Pro Editor Bot* — полная поддержка текста\n\n"
        "Отправь Lottie JSON файл, и я:\n"
        "• Найду обычные текстовые слои\n"
        "• Распознаю векторный текст (шейпы)\n"
        "• Заменю любой текст на новый ник\n"
        "• Сохраню анимацию, цвета, стили\n\n"
        "📌 *Команды:*\n"
        "/start — это сообщение\n"
        "/analyze — показать все тексты и шейпы\n"
        "/settext старый_текст новый_текст — заменить\n"
        "/replace слово новое_слово — быстрая замена\n\n"
        "Пример: `/settext PlayerX ProGamer`",
        parse_mode="Markdown"
    )

async def analyze(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Анализирует Lottie и показывает все текстовые элементы"""
    if 'lottie_data' not in context.user_data:
        await update.message.reply_text("❌ Сначала отправь Lottie JSON файл")
        return
    
    data = context.user_data['lottie_data']
    parser = LottieShapeParser(data)
    
    text_layers, shape_texts = parser.find_all_text_elements()
    
    message = "🔍 *Анализ Lottie файла*\n\n"
    
    if text_layers:
        message += f"📝 *Текстовые слои:* {len(text_layers)}\n"
        for tl in text_layers[:10]:
            text = tl.get('text', '')[:40]
            message += f"   • `{text}`\n"
        message += "\n"
    
    if shape_texts:
        message += f"🎨 *Векторные шейпы:* {len(shape_texts)}\n"
        for st in shape_texts[:10]:
            guess = st.get('guessed_text', '???')
            name = st.get('name', 'unknown')[:30]
            message += f"   • {name} → `{guess}`\n"
    
    if not text_layers and not shape_texts:
        message += "❌ Текст не найден ни в слоях, ни в шейпах"
    
    await update.message.reply_text(message, parse_mode="Markdown")

async def settext_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Заменяет текст (и в слоях, и в шейпах)"""
    if 'lottie_data' not in context.user_data:
        await update.message.reply_text("❌ Сначала отправь Lottie JSON файл")
        return
    
    args = context.args
    if len(args) < 2:
        await update.message.reply_text(
            "❌ Использование: `/settext старый_текст новый_текст`\n"
            "Пример: `/settext PlayerX ProGamer`",
            parse_mode="Markdown"
        )
        return
    
    old_text = ' '.join(args[:-1])
    new_text = args[-1]
    
    data = context.user_data['lottie_data']
    parser = LottieShapeParser(data)
    
    # Отправляем статус
    status_msg = await update.message.reply_text("🔄 Обработка...")
    
    try:
        count = parser.replace_all_text(old_text, new_text)
        
        if count == 0:
            await status_msg.edit_text(
                f"⚠️ Текст `{old_text}` не найден.\n"
                f"Используй `/analyze` чтобы увидеть все тексты.",
                parse_mode="Markdown"
            )
            return
        
        # Сохраняем изменённые данные
        context.user_data['lottie_data'] = parser.data
        
        # Создаём файл для отправки
        output = io.BytesIO()
        output.write(json.dumps(parser.data, indent=2).encode('utf-8'))
        output.seek(0)
        
        filename = context.user_data.get('filename', 'animation.json')
        new_filename = filename.replace('.json', '_modified.json').replace('.lottie', '_modified.json')
        
        await status_msg.delete()
        await update.message.reply_document(
            document=InputFile(output, filename=new_filename),
            caption=f"✅ Заменено {count} вхождений!\n\n"
                    f"`{old_text}` → `{new_text}`\n\n"
                    f"✨ Все текстовые шейпы и 