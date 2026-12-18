# Установка Scrawler на Windows

Пайплайн запускается в PowerShell. Он преобразует размеченный русскоязычный текст с формулами LaTeX в рукописные листы A4. Входной PDF можно разобрать отдельной командой, сверить текст и формулы с оригиналом и затем получить такие же листы. Все команды ниже запускайте из корня пайплайна, где находится этот файл, если в примере явно не меняется каталог.

## 1. Установите инструменты

Для чистой установки понадобятся Windows, интернет, Git, Node.js LTS с npm и `uv`. Python 3.12 установит `uv`. При наличии WinGet можно использовать PowerShell:

```powershell
winget install --id Git.Git -e
winget install --id OpenJS.NodeJS.LTS -e
winget install --id astral-sh.uv -e
```

Если WinGet недоступен, используйте официальные установщики. Откройте новое окно PowerShell после установки и проверьте, что инструменты доступны. [Git for Windows](https://git-scm.com/install/windows), [Node.js](https://nodejs.org/en/download), [uv](https://docs.astral.sh/uv/getting-started/installation/)

```powershell
git --version
node --version
npm.cmd --version
uv --version
```

## 2. Подготовьте модель

Склонируйте репозиторий пайплайна по HTTPS-адресу из кнопки **Code** на GitHub и перейдите в каталог клона. Если уже открыли папку клона, переходите к установке модели.

```powershell
$pipelineUrl = 'https://github.com/OWNER/REPOSITORY.git'
git clone $pipelineUrl Scrawler
Set-Location ./Scrawler
```

Клонирование модели требуется, когда каталога `model/` ещё нет. Если каталог существует, команды проверят версию установленной копии.

```powershell
$modelCommit = 'ed97ff135c8aee81236265cba5a3ec783ee60fab'
if (-not (Test-Path -LiteralPath './model')) {
    git clone https://github.com/Levos06/Scrawler-open.git ./model
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось клонировать Scrawler-open.' }
    git -C ./model checkout --detach $modelCommit
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось выбрать указанную версию Scrawler-open.' }
}
$installedCommit = git -C ./model rev-parse --verify HEAD
if ($LASTEXITCODE -ne 0 -or $installedCommit -ne $modelCommit) {
    throw "Ожидается Scrawler-open версии $modelCommit в model/. Проверьте уже установленную копию."
}

uv python install 3.12
if (-not (Test-Path -LiteralPath './model/.venv/Scripts/python.exe' -PathType Leaf)) {
    uv venv --python 3.12 ./model/.venv
}
$modelPython = (Resolve-Path './model/.venv/Scripts/python.exe').Path
```

Установите пакеты. На Windows с NVIDIA и актуальным драйвером параметр `--torch-backend auto` позволяет `uv` подобрать сборку PyTorch. Для явной установки CPU замените `auto` на `cpu`. CPU подходит для работы, но генерация может занимать значительно больше времени. [Выбор сборки PyTorch в uv](https://docs.astral.sh/uv/guides/integration/pytorch/#automatic-backend-selection)

```powershell
uv pip install --python $modelPython --torch-backend auto -r ./model/requirements.txt
& $modelPython -c "import torch; print('Torch', torch.__version__, 'CUDA available', torch.cuda.is_available())"

Push-Location ./model
try {
    & $modelPython ./download_weights.py --site
    npm.cmd --prefix ./tools/mathjax ci
} finally {
    Pop-Location
}
```

`--site` загружает модели страниц и компоненты для русского текста, включая распознаватель. Для работы пайплайна со смешанным текстом нужны обе группы. Трассировщик фото и английская модель нужны только для отдельных сценариев ниже. Весовые файлы загружаются напрямую с Hugging Face и остаются в `model/`. У кода Scrawler-open лицензия Apache-2.0, у весов CC BY-NC 4.0. Для двуязычной модели и трассировщика авторы дополнительно указывают режим некоммерческого исследования. [Исходники модели](https://github.com/Levos06/Scrawler-open), [карточка весов](https://huggingface.co/levossadtchi/Scrawler-open), [условия трассировщика](https://github.com/Levos06/Scrawler-open/blob/ed97ff135c8aee81236265cba5a3ec783ee60fab/trace/TRAINING_DATA.md)

При первом экспорте `uv` также установит `pymupdf` и `pillow` в собственное окружение. Вручную активировать `model/.venv` не требуется. Если PowerShell блокирует запуск локальных `.ps1`, в используемом окне выполните `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force` либо следуйте принятой на машине политике запуска скриптов.

## 3. Выполните пробную генерацию

Следующий блок берёт публичный образец HWR200 из upstream и его расшифровку из соседнего JSON. Параметр `-ReferenceText` принимает путь к UTF-8-файлу с расшифровкой. Для пробы нужны эти два файла, личные данные можно не добавлять.

```powershell
New-Item -ItemType Directory -Force ./generations, ./references | Out-Null
$job = New-Item -ItemType Directory -Path ('./generations/' + (Get-Date -Format 'yyyy-MM-dd_HHmmss_fff') + '_smoke-test')
$work = (New-Item -ItemType Directory -Path (Join-Path $job.FullName 'work')).FullName
$reference = (Resolve-Path './model/examples/ref_hwr200.npy').Path
$referenceText = Join-Path $work 'ref_hwr200.txt'
$sample = Get-Content -Raw -Encoding UTF8 './model/examples/ref_hwr200.json' | ConvertFrom-Json
[IO.File]::WriteAllText($referenceText, $sample.text, [Text.UTF8Encoding]::new($false))

$page = @'
// @page id=01 format=A4
// @block id=B01 role=setup task=1
1

Решим уравнение.
$x^2=1$.
// @endblock
'@
$pagePath = Join-Path $work 'page_01.txt'
[IO.File]::WriteAllText($pagePath, $page, [Text.UTF8Encoding]::new($false))

& ./tools/scrawler/Generate.ps1 -InputFile $pagePath -Reference $reference -ReferenceText $referenceText -Seed 42 -CheckSeeds 2
Get-ChildItem (Join-Path $job.FullName 'output')
```

Передаём путь к `page_01.txt` явно, чтобы `ref_hwr200.txt` в той же папке не попал в исходники. При успешном запуске в `output/` появятся `page1.png`, `page1.svg`, `page1.pdf` и `pages.pdf`. Проверьте `work/layout-report.json`, замечания в финальном выводе и `work/review-sheet.png`, если генератор создал лист проверки. Откройте `page1.png` и сверьте текст, степень и знак равенства. Модель может пропускать буквы и ошибаться в формулах. Порядок проверки и перерисовки фрагментов описан в [руководстве по генерации](tools/scrawler/README.md).

Для очередной задачи создавайте отдельный `generations/<задача>/work/`, храните исходники в UTF-8, по одному TXT на страницу, и указывайте путь к папке `work/` или список файлов. Если передаёте `work/`, держите текст расшифровки эталона за пределами этой папки. При повторном экспорте сохраните прежний `output/` в другом месте: при старте этот каталог должен отсутствовать.

## 4. Используйте свой эталон

Возьмите одну строку обычного текста длиной примерно 30–50 символов. Используйте собственный почерк или почерк человека, давшего согласие. Штрихи можно извлечь из файла приложения заметок или передать напрямую как JSON с последовательностью штрихов. `make_ref.py` преобразует JSON в NPY. [Поддерживаемые форматы и инструкции](https://github.com/Levos06/Scrawler-open/blob/ed97ff135c8aee81236265cba5a3ec783ee60fab/tablet/README.md)

Для фотографии обрежьте снимок до одной хорошо читаемой строки. При допустимом использовании трассировщика поместите снимок в локальный `references/my_line.png`, затем выполните:

```powershell
$modelPython = (Resolve-Path './model/.venv/Scripts/python.exe').Path
uv pip install --python $modelPython opencv-python
Push-Location ./model
try {
    & $modelPython ./download_weights.py --tracer
    & $modelPython ./trace/scrawler_trace.py ../references/my_line.png --out ../references/my_line.json --svg ../references/my_line.svg
    & $modelPython ./make_ref.py ../references/my_line.json ../references/my_line.npy
} finally {
    Pop-Location
}
```

Откройте `references/my_line.svg` и проверьте, что линия сохранилась и соседние строки не попали в штрихи. Запишите точную расшифровку в `references/my_line.txt` в UTF-8. Если оба файла называются `my_line.npy` и `my_line.txt`, `Generate.ps1` и `Convert-Pdf.ps1` найдут их автоматически. При других именах передайте оба пути через `-Reference` и `-ReferenceText`.

## 5. Преобразуйте PDF

Для PDF с текстовым слоем достаточно основной установки. Для сканов можно установить Tesseract и языковые данные `rus` и `eng`. Проверьте `tesseract --version` и `tesseract --list-langs` в новом окне PowerShell. Без Tesseract можно вручную расшифровать страницы по локальным вырезкам из PDF. [Установка Tesseract](https://tesseract-ocr.github.io/tessdoc/Installation.html)

Создайте `generations/`, если пропустили пробный запуск. Передайте путь к исходному файлу и оба файла эталона. В примере `$reference` и `$referenceText` — пути, полученные в шаге 3. Если подготовили `references/my_line.*`, параметры эталона можно опустить.

```powershell
New-Item -ItemType Directory -Force ./generations | Out-Null
& ./tools/scrawler/Convert-Pdf.ps1 -InputFile 'C:/путь/к/исходнику.pdf' -Reference $reference -ReferenceText $referenceText -PrepareOnly
```

Скрипт выведет путь к папке задачи. Если заданию нужна сверка, код выхода `3` означает, что нужно заполнить `work/pdf-review.json` по исходнику и вырезкам в `work/`, затем выполнить `Convert-Pdf.ps1 -Resume <папка-задачи> -PrepareOnly`. При успешном завершении `-PrepareOnly` проверьте TXT и отчёт компоновки в `work/`. После проверки запустите `-Resume <папка-задачи>` для экспорта в `output/`. Подробности параметров, формул и рисунков приведены в [руководстве по пайплайну](tools/scrawler/README.md).

## 6. Сгенерируйте отдельную строку

Для русской строки используется установленный `--site`. Для английской дополнительно выполните `download_weights.py --bilingual` в каталоге `model` и передайте `--model bilingual`. Режим отдельных строк не обрабатывает формулы LaTeX.

```powershell
$modelPython = (Resolve-Path './model/.venv/Scripts/python.exe').Path
$lineJob = New-Item -ItemType Directory -Path ('./generations/' + (Get-Date -Format 'yyyy-MM-dd_HHmmss_fff') + '_строка')
$lineOutput = Join-Path $lineJob.FullName 'output'
$env:PYTHONUTF8 = '1'
Push-Location ./model
try {
    & $modelPython ./write_line.py 'Пробная строка.' $lineOutput
} finally {
    Pop-Location
}
```

В этом примере `write_line.py` сам использует образец HWR200 и расшифровку из upstream. Для собственного образца передайте `--ref` с полным путём к NPY и `--ref-text` с самим текстом строки. Этот интерфейс `--ref-text` отличается от параметра `-ReferenceText` у PowerShell-скриптов.

## Если установка остановилась

| Симптом | Действие |
| --- | --- |
| `node` или `uv` не найдены | Закройте PowerShell, откройте новое окно, проверьте команды из шага 1. |
| Не найден `model/.venv/Scripts/python.exe` | Создайте окружение по шагу 2 из корня пайплайна. |
| В ошибке указан путь `ckpt_…` | Повторите `download_weights.py --site` из `model/` с интерпретатором из `model/.venv`. |
| MathJax отсутствует | Проверьте `node --version`, затем выполните `npm.cmd --prefix ./model/tools/mathjax ci` из корня. |
| `CUDA available False` на машине с NVIDIA | Проверьте драйвер, `nvidia-smi` и сборку PyTorch. Для расчёта на CPU можно задать `$env:SCRAWLER_DEVICE = 'cpu'` на текущий сеанс. |
| Не найден `references/my_line.*` | Передайте оба пути к тестовому образцу по шагу 3 или подготовьте свой по шагу 4. |
| `output` уже существует | Сохраните прежний результат под другим именем и повторите команду. |
