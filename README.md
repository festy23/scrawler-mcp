# Scrawler MCP

Scrawler превращает русский текст с формулами LaTeX в рукописные листы A4.
На выходе вы получите общий PDF и отдельные PDF, SVG и PNG (300 dpi) для каждого листа.
Можно работать в терминале без запущенного MCP-сервера или поручить генерацию агенту.

## С чего начать

| Задача | Руководство |
|---|---|
| Установить зависимости и подключить агента | [Установка и подключение](docs/setup.md) |
| Превратить TXT с формулами в PDF | [Первый лист и разметка](docs/pages.md) |
| Подготовить фотографию или штрихи с планшета | [Свой почерк](docs/setup.md#свой-почерк) |
| Перенести текст из готового PDF | [Исходный PDF](docs/pages.md#исходный-pdf) |
| Найти нечитаемую формулу и перерисовать её | [Проверка результата](docs/review.md) |

После установки сохраните [пробный текст](docs/pages.md) в `generations/demo/work/page_01.txt` и запустите генератор из корня проекта.

```sh
model/.venv/bin/python tools/scrawler/generate.py --input generations/demo/work
```

В Windows используйте `model\.venv\Scripts\python.exe`. Результат появится в `generations/demo/output/pages.pdf`.

## Происхождение и условия использования

Это форк [vocheat/scrawler-mcp](https://github.com/vocheat/scrawler-mcp).
[Автор исходной обвязки](https://github.com/vocheat/scrawler-mcp/blob/c53170d3903ba76b082a9b64f4a4c08114c49688/README.md#ограничения)
указывает, что лицензию для неё пока не выбрал. Код [Scrawler-open](https://github.com/Levos06/Scrawler-open#license)
опубликован под Apache-2.0. Для [весов](https://huggingface.co/levossadtchi/Scrawler-open) действует CC BY-NC 4.0
с указанием авторства и ограничением на коммерческое использование. У двуязычной модели и трассировщика есть дополнительные ограничения.

[Разработка и тесты](docs/development.md) · [Инструкции агенту](AGENTS.md). Создание и проверка новых навыков описаны в [skill-builder](.agents/skills/skill-builder/SKILL.md).
