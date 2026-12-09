"""Interface strings and locally generated Quality Gate explanations."""
import re

EN = {
    "Профиль": "Profile", "Выйти": "Sign out", "Поиск": "Search", "Найти": "Search",
    "Поиск тикетов QG SA": "QG SA ticket search", "Всего": "Total",
    "Затронутая версия, код или название продукта": "Affected version, product code or name",
    "Последние тикеты QG SA": "Latest QG SA tickets",
    "Продукт": "Product", "Пройдено QG SA": "QG SA passed", "Статус QG SA": "QG SA status",
    "Пройден": "Passed", "Не пройден": "Failed", "из": "of", "Показано": "Showing",
    "Показать ещё": "Show more", "Загрузить таблицу": "Load table", "Повторить загрузку": "Retry",
    "Запросов на АЗ пока нет.": "No security assessments yet.",
    "Запросы АЗ, для которых не удалось определить продукт": "Assessments with an unknown product",
    "Тикет": "Ticket", "Заголовок": "Title", "Статус": "Status", "Приоритет": "Priority",
    "Исполнитель": "Assignee", "Создан": "Created", "Задачи STS": "STS tickets",
    "Показать задачи STS": "Show STS tickets", "Связанных задач STS нет": "No linked STS tickets",
    "По запросу": "Search for", "запросов на анализ защищённости не найдено.": "returned no security assessments.",
    "Quality Gate пройден": "Quality Gate passed", "Quality Gate не пройден": "Quality Gate failed",
    "Не СЗИ": "Non-security product", "Открытых задач нет": "No open tickets",
    "Открытых Critical/Blocker нет": "No open Critical/Blocker tickets",
    "Укажите затронутую версию или код продукта.": "Enter an affected version or a product code.",
    "Не удалось загрузить результаты АЗ из Works.": "Could not load assessments from Works.",
    "Внутренняя ошибка при поиске. Подробности в логах сервера.": "Search failed. See the server logs for details.",
    "Не удалось загрузить справочник продуктов Works.": "Could not load the Works product catalog.",
    "Works вернул некорректный справочник продуктов.": "Works returned an invalid product catalog.",
    "Использованы поля тикетов и локальные названия продуктов.": "Using ticket fields and local product names.",
    "Настройки профиля": "Profile settings", "Кастомизация": "Customization",
    "Фото профиля": "Profile picture", "Загрузить": "Upload", "Выбрать файл": "Choose file",
    "PNG, JPEG или WebP до 10 МБ.": "PNG, JPEG or WebP up to 10 MB.",
    "Выберите PNG, JPEG или WebP до 10 МБ.": "Choose a PNG, JPEG or WebP up to 10 MB.",
    "Аватар обновлён.": "Profile picture updated.",
    "Тема": "Appearance", "Язык интерфейса": "Interface language",
    "Светлая": "Light", "Тёмная": "Dark", "Ключ API": "API key",
    "Создать ключ": "Create key", "Отозвать ключ": "Revoke key",
    "Ключ активен": "Key active", "Скопируйте ключ сейчас. Он показывается один раз.": "Copy this key now. It is shown only once.",
    "API и автоматизация": "API & Automation", "Ключи API": "API keys",
    "Ключей API пока нет.": "No API keys yet.",
    "Создать ключ API": "Generate API key", "Название ключа": "Key name",
    "Например, CI pipeline": "e.g. CI pipeline", "Отмена": "Cancel", "Продукты": "Products",
    "Скопировать": "Copy", "Скопировано": "Copied",
}


def english(value):
    if value in EN:
        return EN[value]
    if value.startswith("Не пройден по "):
        match = re.fullmatch(r"Не пройден по (\d+) из (\d+) запросов АЗ: (.*)", value)
        if match:
            failed, total, keys = match.groups()
            return f"Failed {failed} of {total} assessments: " + keys.replace(" и др.", " and others")
    for start, translation in [
        ("Пройден по всем запросам АЗ: ", "Passed all assessments: "),
        ("Открытых Critical/Blocker: ", "Open Critical/Blocker tickets: "),
        ("Открытых задач: ", "Open tickets: "), ("СЗИ · ", "Security product · "),
    ]:
        if value.startswith(start):
            return translation + value[len(start):]
    suffix = " Использованы поля тикетов и локальные названия продуктов."
    if value.endswith(suffix):
        return english(value[:-len(suffix)]) + " " + EN[suffix.strip()]
    return value


def translator(language):
    return english if language == "en" else str
