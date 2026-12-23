(() => {
  document.querySelectorAll('[data-image-editor]').forEach(editor => {
    const input = editor.querySelector('[data-image-input]');
    const previewList = editor.querySelector('[data-image-preview-list]');
    const status = editor.querySelector('[data-image-status]');
    const form = input && input.closest('form');
    if (!input || !previewList || !form) return;

    const maxFiles = Number(editor.dataset.maxFiles || 4);
    const maxBytes = Number(editor.dataset.maxBytes || 5242880);
    const existingCount = Number(editor.dataset.existingCount || 0);
    const items = [];
    let preparingSubmit = false;

    function setStatus(message) {
      status.textContent = message;
    }

    function syncInputFiles() {
      if (typeof DataTransfer === 'undefined') return false;
      try {
        const transfer = new DataTransfer();
        items.forEach(item => transfer.items.add(item.file));
        input.files = transfer.files;
        return input.files.length === items.length;
      } catch (error) {
        return false;
      }
    }

    function clearPreviews() {
      items.forEach(item => { if (item.wrapper) item.wrapper.remove(); });
      items.length = 0;
      previewList.replaceChildren();
    }

    function getCanvasPoint(canvas, event) {
      const rect = canvas.getBoundingClientRect();
      return {
        x: (event.clientX - rect.left) * (canvas.width / rect.width),
        y: (event.clientY - rect.top) * (canvas.height / rect.height)
      };
    }

    function removeItem(item) {
      const index = items.indexOf(item);
      if (index >= 0) items.splice(index, 1);
      if (item.wrapper) item.wrapper.remove();
      if (!syncInputFiles()) {
        input.value = '';
        clearPreviews();
        setStatus('Список фото очищен. Выберите снимки заново: браузер не поддерживает удаление по одному.');
        return;
      }
      if (items.length === 0) setStatus('');
    }

    function addPreview(file) {
      const item = {file, image: null, canvas: null, dirty: false, wrapper: null};
      items.push(item);
      const card = document.createElement('article');
      card.className = 'image-editor-item';
      item.wrapper = card;

      const header = document.createElement('div');
      header.className = 'image-editor-item-header';
      const filename = document.createElement('strong');
      filename.className = 'image-editor-filename';
      filename.textContent = file.name;
      header.appendChild(filename);

      const toolbar = document.createElement('div');
      toolbar.className = 'image-editor-toolbar';
      const colorLabel = document.createElement('label');
      colorLabel.className = 'image-tool-label';
      colorLabel.append('Цвет ');
      const color = document.createElement('input');
      color.type = 'color';
      color.value = '#e33b3b';
      color.setAttribute('aria-label', 'Цвет карандаша');
      colorLabel.appendChild(color);

      const sizeLabel = document.createElement('label');
      sizeLabel.className = 'image-tool-label image-brush-size';
      sizeLabel.append('Толщина ');
      const size = document.createElement('input');
      size.type = 'range';
      size.min = '2';
      size.max = '18';
      size.value = '7';
      size.setAttribute('aria-label', 'Толщина линии');
      sizeLabel.appendChild(size);

      const reset = document.createElement('button');
      reset.type = 'button';
      reset.className = 'button button-soft button-small';
      reset.textContent = 'Сбросить рисунок';
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'button button-quiet button-small';
      remove.textContent = 'Убрать фото';
      toolbar.append(colorLabel, sizeLabel, reset, remove);

      const canvasWrap = document.createElement('div');
      canvasWrap.className = 'image-editor-canvas-wrap';
      const canvas = document.createElement('canvas');
      canvas.className = 'image-editor-canvas';
      canvas.setAttribute('aria-label', 'Предпросмотр фото: проведите пальцем или мышью, чтобы рисовать');
      canvasWrap.appendChild(canvas);
      card.append(header, toolbar, canvasWrap);
      previewList.appendChild(card);
      item.canvas = canvas;

      const context = canvas.getContext('2d');
      const objectUrl = URL.createObjectURL(file);
      const image = new Image();
      image.onload = () => {
        const scale = Math.min(1, 2400 / Math.max(image.naturalWidth, image.naturalHeight));
        canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
        canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
        context.drawImage(image, 0, 0, canvas.width, canvas.height);
        item.image = image;
        URL.revokeObjectURL(objectUrl);
      };
      image.onerror = () => {
        URL.revokeObjectURL(objectUrl);
        setStatus(`Не удалось открыть «${file.name}». Попробуйте другое изображение.`);
        removeItem(item);
      };
      image.src = objectUrl;

      let drawing = false;
      canvas.addEventListener('pointerdown', event => {
        if (!item.image) return;
        event.preventDefault();
        drawing = true;
        canvas.setPointerCapture(event.pointerId);
        const point = getCanvasPoint(canvas, event);
        const lineWidth = Number(size.value) * (canvas.width / canvas.getBoundingClientRect().width);
        context.fillStyle = color.value;
        context.beginPath();
        context.arc(point.x, point.y, Math.max(1, lineWidth / 2), 0, Math.PI * 2);
        context.fill();
        context.beginPath();
        context.moveTo(point.x, point.y);
        item.dirty = true;
      });
      canvas.addEventListener('pointermove', event => {
        if (!drawing || !item.image) return;
        event.preventDefault();
        const point = getCanvasPoint(canvas, event);
        context.strokeStyle = color.value;
        context.lineWidth = Number(size.value) * (canvas.width / canvas.getBoundingClientRect().width);
        context.lineCap = 'round';
        context.lineJoin = 'round';
        context.lineTo(point.x, point.y);
        context.stroke();
        context.beginPath();
        context.moveTo(point.x, point.y);
        item.dirty = true;
      });
      const stopDrawing = () => { drawing = false; };
      canvas.addEventListener('pointerup', stopDrawing);
      canvas.addEventListener('pointercancel', stopDrawing);
      canvas.addEventListener('lostpointercapture', stopDrawing);

      reset.addEventListener('click', () => {
        if (!item.image) return;
        context.clearRect(0, 0, canvas.width, canvas.height);
        context.drawImage(item.image, 0, 0, canvas.width, canvas.height);
        item.dirty = false;
      });
      remove.addEventListener('click', () => removeItem(item));
    }

    input.addEventListener('change', () => {
      const selected = Array.from(input.files || []);
      const supportsDataTransfer = typeof DataTransfer !== 'undefined';
      if (!supportsDataTransfer) clearPreviews();
      let added = 0;
      const warnings = [];

      selected.forEach(file => {
        if (items.some(item => item.file.name === file.name && item.file.size === file.size && item.file.lastModified === file.lastModified)) {
          return;
        }
        if (items.length + existingCount >= maxFiles) {
          warnings.push(`Можно прикрепить не более ${maxFiles} фото к публикации.`);
          return;
        }
        if (file.size > maxBytes) {
          warnings.push(`«${file.name}» больше 5 МБ — файл пропущен.`);
          return;
        }
        if (file.type && !['image/png', 'image/jpeg', 'image/webp'].includes(file.type)) {
          warnings.push(`«${file.name}»: выберите PNG, JPEG или WebP.`);
          return;
        }
        addPreview(file);
        added += 1;
      });

      const synced = syncInputFiles();
      if (!synced && warnings.length) {
        input.value = '';
        clearPreviews();
        setStatus(`${warnings.join(' ')} Выберите корректные фото и повторите.`);
        return;
      }
      if (!synced && supportsDataTransfer) {
        const nativeFiles = Array.from(input.files || []);
        clearPreviews();
        nativeFiles.forEach(addPreview);
        setStatus('Выберите все фото за один раз: браузер не смог объединить отдельные выборы.');
        return;
      }
      if (warnings.length) setStatus(warnings.join(' '));
      else if (!synced) setStatus('Выберите все фото за один раз. Они будут загружены без пометок, если браузер не поддерживает редактор.');
      else if (added) setStatus(`Выбрано фото: ${items.length}. Нажмите на изображение и нарисуйте пометки.`);
    });

    function canvasToFile(item) {
      return new Promise((resolve, reject) => {
        item.canvas.toBlob(blob => {
          if (!blob) {
            reject(new Error('Не удалось подготовить изображение.'));
            return;
          }
          if (blob.size > maxBytes) {
            reject(new Error('После рисования изображение превышает 5 МБ. Уберите пометки или выберите фото поменьше.'));
            return;
          }
          const baseName = item.file.name.replace(/\.[^.]+$/, '') || 'photo';
          resolve(new File([blob], `${baseName}-marked.png`, {type: 'image/png'}));
        }, 'image/png');
      });
    }

    form.addEventListener('submit', async event => {
      if (preparingSubmit || items.length === 0 || !items.some(item => item.dirty)) return;
      if (typeof DataTransfer === 'undefined') {
        setStatus('Фото загрузится без пометок: браузер не поддерживает подготовку изображения.');
        return;
      }
      event.preventDefault();
      preparingSubmit = true;
      const submitButtons = Array.from(form.querySelectorAll('button[type="submit"],button:not([type])'));
      submitButtons.forEach(button => { button.disabled = true; });
      setStatus('Подготавливаю фото с пометками…');

      try {
        const files = await Promise.all(items.map(item => item.dirty ? canvasToFile(item) : Promise.resolve(item.file)));
        const transfer = new DataTransfer();
        files.forEach(file => transfer.items.add(file));
        input.files = transfer.files;
        HTMLFormElement.prototype.submit.call(form);
      } catch (error) {
        if (input.files && input.files.length) {
          setStatus('Не удалось сохранить пометки, но исходные фото будут отправлены.');
          HTMLFormElement.prototype.submit.call(form);
          return;
        }
        preparingSubmit = false;
        submitButtons.forEach(button => { button.disabled = false; });
        setStatus(error.message || 'Не удалось подготовить фото.');
      }
    });
  });
})();
