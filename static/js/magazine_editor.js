/**
 * Rayha Perfume Magazine — CKEditor 5 Gutenberg/Notion Studio & Custom Blocks
 */
(function () {
    'use strict';

    var perfumeCache = {};
    var activePerfumeFetches = {};
    var widgetRefreshListeners = [];

    function getConfig() {
        var cfg = window.RAYHA_MAGAZINE_CONFIG || {};
        return {
            perfumeSearchUrl: cfg.perfumeSearchUrl || '/magazine/api/admin/perfumes/',
            imageUploadUrl: cfg.imageUploadUrl || '/magazine/api/admin/upload-image/',
            previewUrl: cfg.previewUrl || ''
        };
    }

    function getCsrfToken() {
        var input = document.querySelector('input[name="csrfmiddlewaretoken"]');
        if (input && input.value) {
            return input.value;
        }
        var meta = document.querySelector('meta[name="csrf-token"]');
        if (meta && meta.content) {
            return meta.content;
        }
        var match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
        return match ? decodeURIComponent(match[1]) : '';
    }

    function escapeHtml(str) {
        return String(str || '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function formatFaNumber(num) {
        try {
            return Number(num).toLocaleString('fa-IR');
        } catch (e) {
            return String(num);
        }
    }

    function makeWidget(viewElement, viewWriter, label) {
        viewWriter.setAttribute('contenteditable', 'false', viewElement);
        viewWriter.addClass('ck-widget', viewElement);
        viewWriter.setCustomProperty('widget', true, viewElement);
        viewWriter.setCustomProperty('widgetLabel', label ? [label] : [], viewElement);
        viewWriter.setCustomProperty('addHighlight', function (el, desc, writer) {
            if (desc && desc.classes) {
                writer.addClass(desc.classes, el);
            }
        }, viewElement);
        viewWriter.setCustomProperty('removeHighlight', function (el, desc, writer) {
            if (desc && desc.classes) {
                writer.removeClass(desc.classes, el);
            }
        }, viewElement);
        viewElement.getFillerOffset = function () {
            return null;
        };
        return viewElement;
    }

    function fetchPerfumesByIds(ids) {
        var missing = ids.filter(function (id) {
            return id && !perfumeCache[id] && !activePerfumeFetches[id];
        });
        if (!missing.length) {
            return;
        }
        missing.forEach(function (id) {
            activePerfumeFetches[id] = true;
        });
        var url = getConfig().perfumeSearchUrl + '?ids=' + encodeURIComponent(missing.join(','));
        fetch(url, {
            credentials: 'same-origin',
            headers: { 'X-Requested-With': 'XMLHttpRequest' }
        })
            .then(function (res) {
                return res.ok ? res.json() : { results: [] };
            })
            .then(function (data) {
                (data.results || []).forEach(function (item) {
                    perfumeCache[String(item.id)] = item;
                });
                missing.forEach(function (id) {
                    delete activePerfumeFetches[id];
                    if (!perfumeCache[id]) {
                        perfumeCache[id] = { id: id, missing: true };
                    }
                });
                widgetRefreshListeners.forEach(function (fn) {
                    try {
                        fn();
                    } catch (err) {}
                });
            })
            .catch(function () {
                missing.forEach(function (id) {
                    delete activePerfumeFetches[id];
                });
            });
    }

    function renderPerfumeCardDom(domDoc, perfumeId, customNote, handlers) {
        var wrapper = domDoc.createElement('div');
        wrapper.className = 'rayha-epc-inner';
        var item = perfumeCache[String(perfumeId)];

        if (!item) {
            wrapper.innerHTML =
                '<div class="rayha-epc-info">' +
                '<span class="rayha-epc-badge">کارت معرفی عطر</span>' +
                '<div class="rayha-epc-title">در حال دریافت اطلاعات عطر #' + escapeHtml(perfumeId) + '...</div>' +
                '</div>';
            fetchPerfumesByIds([String(perfumeId)]);
            return wrapper;
        }

        if (item.missing) {
            wrapper.innerHTML =
                '<div class="rayha-epc-info">' +
                '<span class="rayha-epc-badge">کارت معرفی عطر</span>' +
                '<div class="rayha-epc-title">عطر با شناسه #' + escapeHtml(perfumeId) + ' یافت نشد</div>' +
                '</div>';
        } else {
            var thumbHtml = item.image_url
                ? '<img class="rayha-epc-thumb" src="' + escapeHtml(item.image_url) + '" alt="' + escapeHtml(item.name) + '">'
                : '';
            var statusText = !item.is_active
                ? 'غیرفعال در فروشگاه'
                : item.is_available
                ? formatFaNumber(item.final_price) + ' تومان (موجود)'
                : 'ناموجود';
            var noteHtml = customNote
                ? '<div class="rayha-epc-note">' + escapeHtml(customNote) + '</div>'
                : '';

            wrapper.innerHTML =
                thumbHtml +
                '<div class="rayha-epc-info">' +
                '<span class="rayha-epc-badge">کارت معرفی عطر (شناسه: ' + escapeHtml(perfumeId) + ')</span>' +
                '<div class="rayha-epc-title">' + escapeHtml(item.name) + '</div>' +
                '<div class="rayha-epc-meta">' +
                '<span>برند: ' + escapeHtml(item.brand) + '</span>' +
                '<span>وضعیت/قیمت: ' + escapeHtml(statusText) + '</span>' +
                '</div>' +
                noteHtml +
                '</div>';
        }

        var actions = domDoc.createElement('div');
        actions.className = 'rayha-epc-actions';

        var changeBtn = domDoc.createElement('button');
        changeBtn.type = 'button';
        changeBtn.className = 'rayha-widget-btn';
        changeBtn.textContent = 'تغییر عطر';
        changeBtn.addEventListener('mousedown', function (e) {
            e.preventDefault();
            e.stopPropagation();
        });
        changeBtn.addEventListener('click', function (e) {
            e.preventDefault();
            e.stopPropagation();
            handlers.onEdit();
        });

        var delBtn = domDoc.createElement('button');
        delBtn.type = 'button';
        delBtn.className = 'rayha-widget-btn rayha-widget-btn--danger';
        delBtn.textContent = 'حذف';
        delBtn.addEventListener('mousedown', function (e) {
            e.preventDefault();
            e.stopPropagation();
        });
        delBtn.addEventListener('click', function (e) {
            e.preventDefault();
            e.stopPropagation();
            handlers.onDelete();
        });

        actions.appendChild(changeBtn);
        actions.appendChild(delBtn);
        wrapper.appendChild(actions);
        return wrapper;
    }

    /**
     * CKEditor 5 Plugin Class passed via settings.CKEDITOR_5_CONFIGS['magazine']['extraPlugins']
     */
    function RayhaMagazineEditorPlugin(editor) {
        this.editor = editor;
    }

    RayhaMagazineEditorPlugin.pluginName = 'RayhaMagazineEditorPlugin';

    RayhaMagazineEditorPlugin.prototype.init = function () {
        var editor = this.editor;
        var schema = editor.model.schema;
        var conversion = editor.conversion;

        // ------------------------------------------
        // 1. Perfume Card Widget Schema & Conversion
        // ------------------------------------------
        schema.register('perfumeCard', {
            isObject: true,
            allowIn: ['$root', 'editorialCallout'],
            allowAttributes: ['perfumeId', 'customNote']
        });

        conversion.for('upcast').elementToElement({
            view: {
                name: 'div',
                classes: 'rayha-perfume-embed'
            },
            model: function (viewEl, api) {
                var pid = viewEl.getAttribute('data-perfume-id') || '';
                var note = viewEl.getAttribute('data-custom-note') || '';
                if (!/^\d+$/.test(String(pid))) {
                    return null;
                }
                return api.writer.createElement('perfumeCard', {
                    perfumeId: String(pid),
                    customNote: String(note)
                });
            }
        });

        conversion.for('dataDowncast').elementToElement({
            model: 'perfumeCard',
            view: function (modelEl, api) {
                var attrs = {
                    class: 'rayha-perfume-embed',
                    'data-perfume-id': modelEl.getAttribute('perfumeId') || ''
                };
                var note = modelEl.getAttribute('customNote') || '';
                if (note) {
                    attrs['data-custom-note'] = note;
                }
                return api.writer.createContainerElement('div', attrs);
            }
        });

        conversion.for('editingDowncast').elementToElement({
            model: 'perfumeCard',
            view: function (modelEl, api) {
                var viewWriter = api.writer;
                var pid = modelEl.getAttribute('perfumeId') || '';
                var note = modelEl.getAttribute('customNote') || '';

                var container = viewWriter.createContainerElement('div', {
                    class: 'rayha-editor-perfume-card',
                    'data-perfume-id': pid
                });

                var uiEl = viewWriter.createUIElement('div', {}, function (domDoc) {
                    var mount = domDoc.createElement('div');
                    function paint() {
                        mount.innerHTML = '';
                        mount.appendChild(
                            renderPerfumeCardDom(domDoc, pid, note, {
                                onEdit: function () {
                                    if (editor._rayhaStudio) {
                                        editor._rayhaStudio.openPerfumePicker(modelEl);
                                    }
                                },
                                onDelete: function () {
                                    editor.model.change(function (writer) {
                                        writer.remove(modelEl);
                                    });
                                }
                            })
                        );
                    }
                    paint();
                    widgetRefreshListeners.push(function () {
                        if (mount.isConnected) {
                            paint();
                        }
                    });
                    return mount;
                });

                viewWriter.insert(viewWriter.createPositionAt(container, 0), uiEl);
                return makeWidget(container, viewWriter);
            }
        });

        // ------------------------------------------
        // 2. Editorial Callouts (Tip / Warning / Quote)
        // ------------------------------------------
        schema.register('editorialCallout', {
            allowWhere: '$block',
            allowContentOf: '$root',
            allowAttributes: ['calloutType']
        });

        schema.addChildCheck(function (context, childDefinition) {
            if (context.endsWith('editorialCallout') && childDefinition.name === 'editorialCallout') {
                return false;
            }
        });

        conversion.for('upcast').elementToElement({
            view: {
                name: 'aside',
                classes: 'editorial-callout'
            },
            model: function (viewEl, api) {
                var type = viewEl.getAttribute('data-callout') || 'tip';
                if (['tip', 'warning', 'quote'].indexOf(type) === -1) {
                    type = 'tip';
                }
                return api.writer.createElement('editorialCallout', { calloutType: type });
            }
        });

        conversion.for('downcast').elementToElement({
            model: 'editorialCallout',
            view: function (modelEl, api) {
                var type = modelEl.getAttribute('calloutType') || 'tip';
                return api.writer.createContainerElement('aside', {
                    class: 'editorial-callout editorial-callout--' + type,
                    'data-callout': type
                });
            }
        });

        // ------------------------------------------
        // 3. Editorial Video Widget
        // ------------------------------------------
        schema.register('editorialVideo', {
            isObject: true,
            allowIn: ['$root', 'editorialCallout'],
            allowAttributes: ['videoUrl', 'caption']
        });

        conversion.for('upcast').elementToElement({
            view: {
                name: 'figure',
                classes: 'editorial-video'
            },
            model: function (viewEl, api) {
                var videoUrl = viewEl.getAttribute('data-video-url') || '';
                var caption = viewEl.getAttribute('data-caption') || '';
                if (!videoUrl) {
                    return null;
                }
                return api.writer.createElement('editorialVideo', {
                    videoUrl: videoUrl,
                    caption: caption
                });
            }
        });

        conversion.for('dataDowncast').elementToElement({
            model: 'editorialVideo',
            view: function (modelEl, api) {
                var attrs = {
                    class: 'editorial-video',
                    'data-video-url': modelEl.getAttribute('videoUrl') || ''
                };
                var cap = modelEl.getAttribute('caption') || '';
                if (cap) {
                    attrs['data-caption'] = cap;
                }
                return api.writer.createContainerElement('figure', attrs);
            }
        });

        conversion.for('editingDowncast').elementToElement({
            model: 'editorialVideo',
            view: function (modelEl, api) {
                var viewWriter = api.writer;
                var videoUrl = modelEl.getAttribute('videoUrl') || '';
                var caption = modelEl.getAttribute('caption') || '';
                var container = viewWriter.createContainerElement('figure', {
                    class: 'rayha-editor-block-widget'
                });
                var uiEl = viewWriter.createUIElement('div', {}, function (domDoc) {
                    var box = domDoc.createElement('div');
                    box.className = 'rayha-ebw-row';
                    box.innerHTML =
                        '<div class="rayha-ebw-body">' +
                        '<span class="rayha-ebw-tag">بلوک ویدئو</span>' +
                        '<div class="rayha-epc-title" dir="ltr" style="text-align:right;font-size:12.5px;">' + escapeHtml(videoUrl) + '</div>' +
                        (caption ? '<div class="rayha-epc-meta">کپشن: ' + escapeHtml(caption) + '</div>' : '') +
                        '</div>';

                    var actions = domDoc.createElement('div');
                    actions.className = 'rayha-ebw-actions';

                    var editBtn = domDoc.createElement('button');
                    editBtn.type = 'button';
                    editBtn.className = 'rayha-widget-btn';
                    editBtn.textContent = 'ویرایش';
                    editBtn.addEventListener('mousedown', function (e) { e.preventDefault(); e.stopPropagation(); });
                    editBtn.addEventListener('click', function (e) {
                        e.preventDefault(); e.stopPropagation();
                        if (editor._rayhaStudio) editor._rayhaStudio.openVideoModal(modelEl);
                    });

                    var delBtn = domDoc.createElement('button');
                    delBtn.type = 'button';
                    delBtn.className = 'rayha-widget-btn rayha-widget-btn--danger';
                    delBtn.textContent = 'حذف';
                    delBtn.addEventListener('mousedown', function (e) { e.preventDefault(); e.stopPropagation(); });
                    delBtn.addEventListener('click', function (e) {
                        e.preventDefault(); e.stopPropagation();
                        editor.model.change(function (w) { w.remove(modelEl); });
                    });

                    actions.appendChild(editBtn);
                    actions.appendChild(delBtn);
                    box.appendChild(actions);
                    return box;
                });
                viewWriter.insert(viewWriter.createPositionAt(container, 0), uiEl);
                return makeWidget(container, viewWriter);
            }
        });

        // ------------------------------------------
        // 4. Editorial CTA Button Widget
        // ------------------------------------------
        schema.register('editorialCta', {
            isObject: true,
            allowIn: ['$root', 'editorialCallout'],
            allowAttributes: ['ctaText', 'ctaUrl', 'ctaStyle']
        });

        conversion.for('upcast').elementToElement({
            view: {
                name: 'div',
                classes: 'editorial-cta-block'
            },
            model: function (viewEl, api) {
                var style = viewEl.getAttribute('data-cta-style') || 'primary';
                var href = '';
                var text = '';
                var children = Array.from(viewEl.getChildren());
                for (var i = 0; i < children.length; i++) {
                    if (children[i].is('element', 'a')) {
                        href = children[i].getAttribute('href') || '';
                        text = Array.from(children[i].getChildren())
                            .map(function (c) { return c.is('$text') ? c.data : ''; })
                            .join('')
                            .trim();
                        break;
                    }
                }
                if (!href || !text) {
                    return null;
                }
                return api.writer.createElement('editorialCta', {
                    ctaText: text,
                    ctaUrl: href,
                    ctaStyle: style
                });
            }
        });

        conversion.for('dataDowncast').elementToElement({
            model: 'editorialCta',
            view: function (modelEl, api) {
                var viewWriter = api.writer;
                var style = modelEl.getAttribute('ctaStyle') || 'primary';
                var text = modelEl.getAttribute('ctaText') || 'مشاهده بیشتر';
                var url = modelEl.getAttribute('ctaUrl') || '#';
                var wrap = viewWriter.createContainerElement('div', {
                    class: 'editorial-cta-block',
                    'data-cta-style': style
                });
                var link = viewWriter.createContainerElement('a', {
                    class: 'editorial-cta-btn editorial-cta-btn--' + style,
                    href: url
                });
                viewWriter.insert(viewWriter.createPositionAt(link, 0), viewWriter.createText(text));
                viewWriter.insert(viewWriter.createPositionAt(wrap, 0), link);
                return wrap;
            }
        });

        conversion.for('editingDowncast').elementToElement({
            model: 'editorialCta',
            view: function (modelEl, api) {
                var viewWriter = api.writer;
                var style = modelEl.getAttribute('ctaStyle') || 'primary';
                var text = modelEl.getAttribute('ctaText') || '';
                var url = modelEl.getAttribute('ctaUrl') || '';
                var container = viewWriter.createContainerElement('div', {
                    class: 'rayha-editor-block-widget'
                });
                var uiEl = viewWriter.createUIElement('div', {}, function (domDoc) {
                    var box = domDoc.createElement('div');
                    box.className = 'rayha-ebw-row';
                    box.innerHTML =
                        '<div class="rayha-ebw-body">' +
                        '<span class="rayha-ebw-tag">بلوک دکمه و CTA (' + escapeHtml(style) + ')</span>' +
                        '<div class="rayha-epc-title">' + escapeHtml(text) + '</div>' +
                        '<div class="rayha-epc-meta" dir="ltr" style="text-align:right;">' + escapeHtml(url) + '</div>' +
                        '</div>';

                    var actions = domDoc.createElement('div');
                    actions.className = 'rayha-ebw-actions';

                    var editBtn = domDoc.createElement('button');
                    editBtn.type = 'button';
                    editBtn.className = 'rayha-widget-btn';
                    editBtn.textContent = 'ویرایش';
                    editBtn.addEventListener('mousedown', function (e) { e.preventDefault(); e.stopPropagation(); });
                    editBtn.addEventListener('click', function (e) {
                        e.preventDefault(); e.stopPropagation();
                        if (editor._rayhaStudio) editor._rayhaStudio.openCtaModal(modelEl);
                    });

                    var delBtn = domDoc.createElement('button');
                    delBtn.type = 'button';
                    delBtn.className = 'rayha-widget-btn rayha-widget-btn--danger';
                    delBtn.textContent = 'حذف';
                    delBtn.addEventListener('mousedown', function (e) { e.preventDefault(); e.stopPropagation(); });
                    delBtn.addEventListener('click', function (e) {
                        e.preventDefault(); e.stopPropagation();
                        editor.model.change(function (w) { w.remove(modelEl); });
                    });

                    actions.appendChild(editBtn);
                    actions.appendChild(delBtn);
                    box.appendChild(actions);
                    return box;
                });
                viewWriter.insert(viewWriter.createPositionAt(container, 0), uiEl);
                return makeWidget(container, viewWriter);
            }
        });

        // ------------------------------------------
        // 5. Editorial Image + Text Widget
        // ------------------------------------------
        schema.register('editorialMediaText', {
            isObject: true,
            allowIn: ['$root'],
            allowAttributes: ['imageSrc', 'imageAlt', 'layout', 'headingText', 'bodyText']
        });

        function readViewText(el) {
            var out = [];
            Array.from(el.getChildren()).forEach(function (child) {
                if (child.is('$text')) {
                    out.push(child.data);
                } else if (child.is('element')) {
                    out.push(readViewText(child));
                }
            });
            return out.join('');
        }

        conversion.for('upcast').elementToElement({
            view: {
                name: 'div',
                classes: 'editorial-media-text'
            },
            model: function (viewEl, api) {
                var layout = viewEl.getAttribute('data-layout') || 'image-right';
                var imageSrc = '';
                var imageAlt = '';
                var headingText = '';
                var bodyLines = [];

                Array.from(viewEl.getChildren()).forEach(function (col) {
                    if (!col.is('element')) return;
                    if (col.hasClass('editorial-media-text__media')) {
                        Array.from(col.getChildren()).forEach(function (c) {
                            if (c.is('element', 'img')) {
                                imageSrc = c.getAttribute('src') || '';
                                imageAlt = c.getAttribute('alt') || '';
                            }
                        });
                    } else if (col.hasClass('editorial-media-text__body')) {
                        Array.from(col.getChildren()).forEach(function (c) {
                            if (c.is('element', 'h3') || c.is('element', 'h4')) {
                                headingText = readViewText(c).trim();
                            } else if (c.is('element', 'p')) {
                                var t = readViewText(c).trim();
                                if (t) bodyLines.push(t);
                            }
                        });
                    }
                });

                if (!imageSrc) {
                    return null;
                }
                return api.writer.createElement('editorialMediaText', {
                    imageSrc: imageSrc,
                    imageAlt: imageAlt,
                    layout: layout,
                    headingText: headingText,
                    bodyText: bodyLines.join('\n')
                });
            }
        });

        conversion.for('dataDowncast').elementToElement({
            model: 'editorialMediaText',
            view: function (modelEl, api) {
                var w = api.writer;
                var layout = modelEl.getAttribute('layout') || 'image-right';
                var imageSrc = modelEl.getAttribute('imageSrc') || '';
                var imageAlt = modelEl.getAttribute('imageAlt') || '';
                var headingText = modelEl.getAttribute('headingText') || '';
                var bodyText = modelEl.getAttribute('bodyText') || '';

                var root = w.createContainerElement('div', {
                    class: 'editorial-media-text editorial-media-text--' + layout,
                    'data-layout': layout
                });
                var mediaCol = w.createContainerElement('div', { class: 'editorial-media-text__media' });
                var img = w.createEmptyElement('img', {
                    src: imageSrc,
                    alt: imageAlt,
                    loading: 'lazy'
                });
                w.insert(w.createPositionAt(mediaCol, 0), img);

                var bodyCol = w.createContainerElement('div', { class: 'editorial-media-text__body' });
                if (headingText) {
                    var h3 = w.createContainerElement('h3');
                    w.insert(w.createPositionAt(h3, 0), w.createText(headingText));
                    w.insert(w.createPositionAt(bodyCol, 'end'), h3);
                }
                bodyText.split(/\n+/).forEach(function (line) {
                    var trimmed = line.trim();
                    if (trimmed) {
                        var p = w.createContainerElement('p');
                        w.insert(w.createPositionAt(p, 0), w.createText(trimmed));
                        w.insert(w.createPositionAt(bodyCol, 'end'), p);
                    }
                });

                w.insert(w.createPositionAt(root, 0), mediaCol);
                w.insert(w.createPositionAt(root, 'end'), bodyCol);
                return root;
            }
        });

        conversion.for('editingDowncast').elementToElement({
            model: 'editorialMediaText',
            view: function (modelEl, api) {
                var viewWriter = api.writer;
                var imageSrc = modelEl.getAttribute('imageSrc') || '';
                var imageAlt = modelEl.getAttribute('imageAlt') || '';
                var headingText = modelEl.getAttribute('headingText') || '';
                var bodyText = modelEl.getAttribute('bodyText') || '';
                var layout = modelEl.getAttribute('layout') || 'image-right';

                var container = viewWriter.createContainerElement('div', {
                    class: 'rayha-editor-block-widget'
                });
                var uiEl = viewWriter.createUIElement('div', {}, function (domDoc) {
                    var box = domDoc.createElement('div');
                    box.className = 'rayha-ebw-row';
                    box.innerHTML =
                        '<div class="rayha-ebw-body">' +
                        '<span class="rayha-ebw-tag">بلوک تصویر و متن (' + (layout === 'image-left' ? 'تصویر چپ' : 'تصویر راست') + ')</span>' +
                        '<div class="rayha-ebw-media-preview">' +
                        '<img src="' + escapeHtml(imageSrc) + '" alt="' + escapeHtml(imageAlt) + '">' +
                        '<div>' +
                        (headingText ? '<div class="rayha-epc-title">' + escapeHtml(headingText) + '</div>' : '') +
                        '<div class="rayha-epc-meta">' + escapeHtml(bodyText.slice(0, 120)) + (bodyText.length > 120 ? '…' : '') + '</div>' +
                        '</div></div></div>';

                    var actions = domDoc.createElement('div');
                    actions.className = 'rayha-ebw-actions';

                    var editBtn = domDoc.createElement('button');
                    editBtn.type = 'button';
                    editBtn.className = 'rayha-widget-btn';
                    editBtn.textContent = 'ویرایش';
                    editBtn.addEventListener('mousedown', function (e) { e.preventDefault(); e.stopPropagation(); });
                    editBtn.addEventListener('click', function (e) {
                        e.preventDefault(); e.stopPropagation();
                        if (editor._rayhaStudio) editor._rayhaStudio.openMediaTextModal(modelEl);
                    });

                    var delBtn = domDoc.createElement('button');
                    delBtn.type = 'button';
                    delBtn.className = 'rayha-widget-btn rayha-widget-btn--danger';
                    delBtn.textContent = 'حذف';
                    delBtn.addEventListener('mousedown', function (e) { e.preventDefault(); e.stopPropagation(); });
                    delBtn.addEventListener('click', function (e) {
                        e.preventDefault(); e.stopPropagation();
                        editor.model.change(function (w) { w.remove(modelEl); });
                    });

                    actions.appendChild(editBtn);
                    actions.appendChild(delBtn);
                    box.appendChild(actions);
                    return box;
                });
                viewWriter.insert(viewWriter.createPositionAt(container, 0), uiEl);
                return makeWidget(container, viewWriter);
            }
        });

        editor.on('ready', function () {
            initStudioUI(editor);
        });
    };

    window.rayhaMagazineEditorPlugin = RayhaMagazineEditorPlugin;

    // =========================================================================
    // Gutenberg Studio Bar, Modals, Slash Commands, Image Actions, SEO Analyzer
    // =========================================================================
    function initStudioUI(editor) {
        var cfg = getConfig();
        var editorEl = editor.ui.view.element;
        if (!editorEl || !editorEl.parentNode) {
            return;
        }

        function insertModelElement(el) {
            editor.model.change(function (writer) {
                var insertPos = editor.model.document.selection.getFirstPosition();
                var tableAncestor = insertPos.findAncestor('table');
                var calloutAncestor = insertPos.findAncestor('editorialCallout');
                var block = insertPos.findAncestor('paragraph') || insertPos.parent;

                if (tableAncestor && tableAncestor.parent) {
                    writer.insert(el, writer.createPositionAfter(tableAncestor));
                } else if (calloutAncestor && calloutAncestor.parent) {
                    writer.insert(el, writer.createPositionAfter(calloutAncestor));
                } else if (block && block.is('element', 'paragraph') && block.isEmpty && editor.model.schema.checkChild(block.parent, el)) {
                    var parent = block.parent;
                    var idx = parent.getChildIndex(block);
                    writer.insert(el, parent, idx);
                    writer.remove(block);
                } else {
                    editor.model.insertObject(el, null, null, { findOptimalPosition: 'auto' });
                }

                // Place the caret in the next paragraph so editing can continue immediately.
                var after = writer.createPositionAfter(el);
                if (el.nextSibling && el.nextSibling.is('element', 'paragraph')) {
                    writer.setSelection(el.nextSibling, 0);
                } else if (after.parent && editor.model.schema.checkChild(after.parent, 'paragraph')) {
                    var nextPara = writer.createElement('paragraph');
                    writer.insert(nextPara, after);
                    writer.setSelection(nextPara, 0);
                } else {
                    writer.setSelection(el, 'on');
                }
            });
            editor.editing.view.focus();
        }

        function insertCallout(type, defaultHeading) {
            editor.model.change(function (writer) {
                var callout = writer.createElement('editorialCallout', { calloutType: type });
                var pTitle = writer.createElement('paragraph');
                var boldText = writer.createText(defaultHeading + ':', { bold: true });
                writer.insert(boldText, pTitle, 0);
                var pBody = writer.createElement('paragraph');
                writer.insert(writer.createText('متن خود را اینجا بنویسید...'), pBody, 0);
                writer.insert(pTitle, callout, 0);
                writer.insert(pBody, callout, 1);

                editor.model.insertContent(callout);
                var after = writer.createPositionAfter(callout);
                if (after.parent && after.parent.is('element', '$root') && !callout.nextSibling) {
                    writer.insert(writer.createElement('paragraph'), after);
                }
                writer.setSelection(pBody, 'end');
            });
            editor.editing.view.focus();
        }

        // ------------------------------------------
        // Top Gutenberg-Style Block Inserter Bar
        // ------------------------------------------
        var studioBar = document.createElement('div');
        studioBar.className = 'rayha-studio-bar';
        studioBar.innerHTML =
            '<div class="rayha-studio-buttons">' +
            '<button type="button" class="rayha-studio-btn rayha-studio-btn--perfume" id="rayha-insert-perfume-card-btn" data-action="perfume-card">' +
            '<span>✨ افزودن کارت عطر</span>' +
            '</button>' +
            '<button type="button" class="rayha-studio-btn" data-action="callout-tip">نکته مهم (Tip)</button>' +
            '<button type="button" class="rayha-studio-btn" data-action="callout-warning">هشدار (Warning)</button>' +
            '<button type="button" class="rayha-studio-btn" data-action="callout-quote">نقل‌قول ویژه</button>' +
            '<button type="button" class="rayha-studio-btn" data-action="media-text">تصویر و متن</button>' +
            '<button type="button" class="rayha-studio-btn" data-action="cta">دکمه و CTA</button>' +
            '<button type="button" class="rayha-studio-btn" data-action="video">بلوک ویدئو</button>' +
            '<button type="button" class="rayha-studio-btn" data-action="table">جدول</button>' +
            '<button type="button" class="rayha-studio-btn" data-action="hr">جداکننده</button>' +
            '<button type="button" class="rayha-studio-btn" id="rayha-replace-image-btn" disabled title="یک تصویر داخل متن را انتخاب کنید">جایگزینی تصویر</button>' +
            '<button type="button" class="rayha-studio-btn rayha-studio-btn--danger" id="rayha-delete-image-btn" disabled title="یک تصویر داخل متن را انتخاب کنید">حذف تصویر</button>' +
            '</div>' +
            '<div class="rayha-studio-meta">' +
            '<span class="rayha-studio-slash-hint">دسترسی سریع: تایپ <strong>/</strong> در سطر خالی</span>' +
            '<span class="rayha-studio-reading-badge" id="rayha-studio-reading-badge">۱ دقیقه مطالعه</span>' +
            '</div>';

        editorEl.parentNode.insertBefore(studioBar, editorEl);

        // Use a hidden input to replace the selected image without opening the insert-image dialog.
        var replaceFileInput = document.createElement('input');
        replaceFileInput.type = 'file';
        replaceFileInput.accept = 'image/jpeg,image/png,image/webp,image/gif';
        replaceFileInput.style.display = 'none';
        document.body.appendChild(replaceFileInput);

        function getSelectedImageModel() {
            var sel = editor.model.document.selection.getSelectedElement();
            if (sel && (sel.name === 'imageBlock' || sel.name === 'imageInline')) {
                return sel;
            }
            return null;
        }

        var replaceImgBtn = studioBar.querySelector('#rayha-replace-image-btn');
        var deleteImgBtn = studioBar.querySelector('#rayha-delete-image-btn');

        function syncImageButtons() {
            var hasImg = !!getSelectedImageModel();
            replaceImgBtn.disabled = !hasImg;
            deleteImgBtn.disabled = !hasImg;
        }

        editor.model.document.selection.on('change:range', syncImageButtons);

        replaceImgBtn.addEventListener('click', function () {
            if (!getSelectedImageModel()) return;
            replaceFileInput.value = '';
            replaceFileInput.click();
        });

        replaceFileInput.addEventListener('change', function () {
            var file = replaceFileInput.files && replaceFileInput.files[0];
            var targetImg = getSelectedImageModel();
            if (!file || !targetImg) return;

            var formData = new FormData();
            formData.append('upload', file);

            replaceImgBtn.disabled = true;
            replaceImgBtn.textContent = 'در حال آپلود...';

            fetch(cfg.imageUploadUrl, {
                method: 'POST',
                credentials: 'same-origin',
                headers: { 'X-CSRFToken': getCsrfToken() },
                body: formData
            })
                .then(function (r) { return r.json(); })
                .then(function (data) {
                    if (data && data.url) {
                        editor.model.change(function (writer) {
                            writer.setAttribute('src', data.url, targetImg);
                        });
                    } else if (data && data.error && data.error.message) {
                        alert(data.error.message);
                    }
                })
                .catch(function () {
                    alert('خطا در جایگزینی تصویر.');
                })
                .finally(function () {
                    replaceImgBtn.textContent = 'جایگزینی تصویر';
                    syncImageButtons();
                });
        });

        deleteImgBtn.addEventListener('click', function () {
            var targetImg = getSelectedImageModel();
            if (!targetImg) return;
            editor.model.change(function (writer) {
                writer.remove(targetImg);
            });
            syncImageButtons();
        });

        // ------------------------------------------
        // Live Reading Time & Word Count
        // ------------------------------------------
        var readingBadge = studioBar.querySelector('#rayha-studio-reading-badge');
        function updateReadingStats() {
            var tmp = document.createElement('div');
            tmp.innerHTML = editor.getData();
            var text = (tmp.textContent || tmp.innerText || '').trim();
            var words = text ? text.split(/\s+/).length : 0;
            var mins = Math.max(1, Math.ceil(words / 185));
            readingBadge.textContent = formatFaNumber(words) + ' کلمه • حدود ' + formatFaNumber(mins) + ' دقیقه مطالعه';
        }
        updateReadingStats();
        editor.model.document.on('change:data', updateReadingStats);

        // ------------------------------------------
        // Modals Helper
        // ------------------------------------------
        function createModal(titleText, bodyHtml, footerHtml) {
            var backdrop = document.createElement('div');
            backdrop.className = 'rayha-modal-backdrop';
            backdrop.innerHTML =
                '<div class="rayha-modal" role="dialog" aria-modal="true">' +
                '<div class="rayha-modal-header">' +
                '<h3>' + escapeHtml(titleText) + '</h3>' +
                '<button type="button" class="rayha-modal-close" aria-label="بستن">&times;</button>' +
                '</div>' +
                '<div class="rayha-modal-body">' + bodyHtml + '</div>' +
                '<div class="rayha-modal-footer">' + footerHtml + '</div>' +
                '</div>';
            document.body.appendChild(backdrop);

            function close() {
                backdrop.classList.remove('is-open');
            }
            backdrop.querySelector('.rayha-modal-close').addEventListener('click', close);
            backdrop.addEventListener('click', function (e) {
                if (e.target === backdrop) close();
            });
            backdrop.querySelectorAll('[data-modal-cancel]').forEach(function (btn) {
                btn.addEventListener('click', close);
            });

            return {
                el: backdrop,
                open: function () { backdrop.classList.add('is-open'); },
                close: close
            };
        }

        // 1) Perfume Picker Modal
        var perfumeModal = createModal(
            'انتخاب عطر برای معرفی داخل مقاله',
            '<div class="rayha-modal-field">' +
            '<label for="rayha-perfume-search-input">جستجوی نام عطر، نام انگلیسی یا برند:</label>' +
            '<input type="text" id="rayha-perfume-search-input" class="rayha-modal-input" placeholder="مثال: اونتوس، دیور ساواج، شنل...">' +
            '</div>' +
            '<div class="rayha-modal-field">' +
            '<label for="rayha-perfume-custom-note">یادداشت کوتاه سردبیر روی این کارت (اختیاری):</label>' +
            '<input type="text" id="rayha-perfume-custom-note" class="rayha-modal-input" maxlength="240" placeholder="مثال: پیشنهاد ویژه رایحا برای مجالس رسمی زمستان">' +
            '</div>' +
            '<div class="rayha-perfume-results" id="rayha-perfume-results"></div>',
            '<button type="button" class="rayha-admin-btn rayha-admin-btn--secondary" data-modal-cancel>انصراف</button>' +
            '<button type="button" class="rayha-admin-btn rayha-admin-btn--primary" id="rayha-perfume-confirm-btn" disabled>افزودن کارت عطر</button>'
        );

        var perfumeSearchInput = perfumeModal.el.querySelector('#rayha-perfume-search-input');
        var perfumeNoteInput = perfumeModal.el.querySelector('#rayha-perfume-custom-note');
        var perfumeResultsEl = perfumeModal.el.querySelector('#rayha-perfume-results');
        var perfumeConfirmBtn = perfumeModal.el.querySelector('#rayha-perfume-confirm-btn');
        var selectedPerfumeId = null;
        var editingPerfumeModelEl = null;
        var searchTimer = null;

        function loadPerfumes(query) {
            perfumeResultsEl.innerHTML = '<div style="padding:12px;color:#6b7280;font-size:12.5px;">در حال جستجو...</div>';
            fetch(cfg.perfumeSearchUrl + '?q=' + encodeURIComponent(query || ''), {
                credentials: 'same-origin',
                headers: { 'X-Requested-With': 'XMLHttpRequest' }
            })
                .then(function (r) { return r.json(); })
                .then(function (data) {
                    var items = data.results || [];
                    if (!items.length) {
                        perfumeResultsEl.innerHTML = '<div style="padding:14px;color:#6b7280;text-align:center;font-size:12.5px;">محصولی با این مشخصات یافت نشد.</div>';
                        return;
                    }
                    perfumeResultsEl.innerHTML = '';
                    items.forEach(function (item) {
                        perfumeCache[String(item.id)] = item;
                        var opt = document.createElement('div');
                        opt.className = 'rayha-perfume-option' + (String(item.id) === String(selectedPerfumeId) ? ' is-selected' : '');
                        var priceTxt = !item.is_active
                            ? 'غیرفعال'
                            : item.is_available
                            ? formatFaNumber(item.final_price) + ' تومان'
                            : 'ناموجود';
                        opt.innerHTML =
                            (item.image_url ? '<img src="' + escapeHtml(item.image_url) + '" alt="">' : '') +
                            '<div class="rayha-perfume-option-info">' +
                            '<div class="rayha-perfume-option-title">' + escapeHtml(item.name) + '</div>' +
                            '<div class="rayha-perfume-option-sub">' + escapeHtml(item.brand) + ' • ' + escapeHtml(priceTxt) + '</div>' +
                            '</div>';
                        opt.addEventListener('click', function () {
                            selectedPerfumeId = String(item.id);
                            perfumeResultsEl.querySelectorAll('.rayha-perfume-option').forEach(function (el) {
                                el.classList.remove('is-selected');
                            });
                            opt.classList.add('is-selected');
                            perfumeConfirmBtn.disabled = false;
                        });
                        opt.addEventListener('dblclick', function () {
                            selectedPerfumeId = String(item.id);
                            perfumeConfirmBtn.click();
                        });
                        perfumeResultsEl.appendChild(opt);
                    });
                })
                .catch(function () {
                    perfumeResultsEl.innerHTML = '<div style="padding:12px;color:#b91c1c;">خطا در ارتباط با سرور.</div>';
                });
        }

        perfumeSearchInput.addEventListener('input', function () {
            clearTimeout(searchTimer);
            searchTimer = setTimeout(function () {
                loadPerfumes(perfumeSearchInput.value.trim());
            }, 220);
        });

        perfumeConfirmBtn.addEventListener('click', function () {
            if (!selectedPerfumeId) return;
            var note = perfumeNoteInput.value.trim();
            if (editingPerfumeModelEl) {
                editor.model.change(function (writer) {
                    writer.setAttribute('perfumeId', String(selectedPerfumeId), editingPerfumeModelEl);
                    writer.setAttribute('customNote', note, editingPerfumeModelEl);
                });
            } else {
                editor.model.change(function (writer) {
                    var el = writer.createElement('perfumeCard', {
                        perfumeId: String(selectedPerfumeId),
                        customNote: note
                    });
                    insertModelElement(el);
                });
            }
            perfumeModal.close();
        });

        function openPerfumePicker(targetModelEl) {
            editingPerfumeModelEl = targetModelEl || null;
            selectedPerfumeId = targetModelEl ? targetModelEl.getAttribute('perfumeId') : null;
            perfumeNoteInput.value = targetModelEl ? (targetModelEl.getAttribute('customNote') || '') : '';
            perfumeConfirmBtn.disabled = !selectedPerfumeId;
            perfumeConfirmBtn.textContent = targetModelEl ? 'به‌روزرسانی کارت عطر' : 'افزودن کارت عطر';
            perfumeSearchInput.value = '';
            perfumeModal.open();
            loadPerfumes('');
            setTimeout(function () { perfumeSearchInput.focus(); }, 60);
        }

        // 2) Video Modal
        var videoModal = createModal(
            'افزودن بلوک ویدئو',
            '<div class="rayha-modal-field">' +
            '<label for="rayha-video-url">لینک ویدئو (آپارات، یوتیوب، ویمئو یا فایل MP4):</label>' +
            '<input type="url" id="rayha-video-url" class="rayha-modal-input" dir="ltr" placeholder="https://www.aparat.com/v/..."></div>' +
            '<div class="rayha-modal-field">' +
            '<label for="rayha-video-caption">کپشن زیر ویدئو (اختیاری):</label>' +
            '<input type="text" id="rayha-video-caption" class="rayha-modal-input" placeholder="توضیح کوتاه درباره ویدئو"></div>',
            '<button type="button" class="rayha-admin-btn rayha-admin-btn--secondary" data-modal-cancel>انصراف</button>' +
            '<button type="button" class="rayha-admin-btn rayha-admin-btn--primary" id="rayha-video-confirm-btn">درج ویدئو</button>'
        );
        var editingVideoEl = null;
        function openVideoModal(targetEl) {
            editingVideoEl = targetEl || null;
            videoModal.el.querySelector('#rayha-video-url').value = targetEl ? (targetEl.getAttribute('videoUrl') || '') : '';
            videoModal.el.querySelector('#rayha-video-caption').value = targetEl ? (targetEl.getAttribute('caption') || '') : '';
            videoModal.open();
        }
        videoModal.el.querySelector('#rayha-video-confirm-btn').addEventListener('click', function () {
            var url = videoModal.el.querySelector('#rayha-video-url').value.trim();
            var caption = videoModal.el.querySelector('#rayha-video-caption').value.trim();
            if (!url) {
                alert('لطفاً لینک ویدئو را وارد کنید.');
                return;
            }
            if (editingVideoEl) {
                editor.model.change(function (w) {
                    w.setAttribute('videoUrl', url, editingVideoEl);
                    w.setAttribute('caption', caption, editingVideoEl);
                });
            } else {
                editor.model.change(function (w) {
                    insertModelElement(w.createElement('editorialVideo', { videoUrl: url, caption: caption }));
                });
            }
            videoModal.close();
        });

        // 3) CTA Button Modal
        var ctaModal = createModal(
            'افزودن دکمه فراخوان اقدام (CTA)',
            '<div class="rayha-modal-field"><label for="rayha-cta-text">متن دکمه:</label>' +
            '<input type="text" id="rayha-cta-text" class="rayha-modal-input" placeholder="مثال: مشاهده عطرهای خنک تابستانی"></div>' +
            '<div class="rayha-modal-field"><label for="rayha-cta-url">لینک مقصد:</label>' +
            '<input type="text" id="rayha-cta-url" class="rayha-modal-input" dir="ltr" placeholder="/products/ یا https://..."></div>' +
            '<div class="rayha-modal-field"><label for="rayha-cta-style">ظاهر دکمه:</label>' +
            '<select id="rayha-cta-style" class="rayha-modal-select">' +
            '<option value="primary">بنفش لوکس (اصلی)</option>' +
            '<option value="gold">طلایی اختصاصی</option>' +
            '<option value="outline">حاشیه‌دار مینیمال</option>' +
            '</select></div>',
            '<button type="button" class="rayha-admin-btn rayha-admin-btn--secondary" data-modal-cancel>انصراف</button>' +
            '<button type="button" class="rayha-admin-btn rayha-admin-btn--primary" id="rayha-cta-confirm-btn">درج دکمه</button>'
        );
        var editingCtaEl = null;
        function openCtaModal(targetEl) {
            editingCtaEl = targetEl || null;
            ctaModal.el.querySelector('#rayha-cta-text').value = targetEl ? (targetEl.getAttribute('ctaText') || '') : '';
            ctaModal.el.querySelector('#rayha-cta-url').value = targetEl ? (targetEl.getAttribute('ctaUrl') || '') : '';
            ctaModal.el.querySelector('#rayha-cta-style').value = targetEl ? (targetEl.getAttribute('ctaStyle') || 'primary') : 'primary';
            ctaModal.open();
        }
        ctaModal.el.querySelector('#rayha-cta-confirm-btn').addEventListener('click', function () {
            var text = ctaModal.el.querySelector('#rayha-cta-text').value.trim();
            var url = ctaModal.el.querySelector('#rayha-cta-url').value.trim();
            var style = ctaModal.el.querySelector('#rayha-cta-style').value;
            if (!text || !url) {
                alert('متن دکمه و لینک مقصد الزامی است.');
                return;
            }
            if (editingCtaEl) {
                editor.model.change(function (w) {
                    w.setAttribute('ctaText', text, editingCtaEl);
                    w.setAttribute('ctaUrl', url, editingCtaEl);
                    w.setAttribute('ctaStyle', style, editingCtaEl);
                });
            } else {
                editor.model.change(function (w) {
                    insertModelElement(w.createElement('editorialCta', { ctaText: text, ctaUrl: url, ctaStyle: style }));
                });
            }
            ctaModal.close();
        });

        // 4) Image + Text Modal
        var mediaTextModal = createModal(
            'بلوک تصویر و متن دو ستونه',
            '<div class="rayha-modal-field"><label>آپلود تصویر (یا وارد کردن آدرس):</label>' +
            '<div style="display:flex;gap:8px;align-items:center;">' +
            '<input type="text" id="rayha-mt-src" class="rayha-modal-input" dir="ltr" placeholder="/media/..."> ' +
            '<input type="file" id="rayha-mt-file" accept="image/jpeg,image/png,image/webp,image/gif" style="max-width:190px;">' +
            '</div></div>' +
            '<div class="rayha-modal-field"><label for="rayha-mt-alt">متن جایگزین تصویر (Alt Text):</label>' +
            '<input type="text" id="rayha-mt-alt" class="rayha-modal-input" placeholder="توضیح تصویر برای سئو"></div>' +
            '<div class="rayha-modal-field"><label for="rayha-mt-layout">چینش ستون‌ها:</label>' +
            '<select id="rayha-mt-layout" class="rayha-modal-select">' +
            '<option value="image-right">تصویر در سمت راست، متن در سمت چپ</option>' +
            '<option value="image-left">تصویر در سمت چپ، متن در سمت راست</option>' +
            '</select></div>' +
            '<div class="rayha-modal-field"><label for="rayha-mt-heading">تیتر بخش (اختیاری):</label>' +
            '<input type="text" id="rayha-mt-heading" class="rayha-modal-input" placeholder="عنوان کوتاه بخش"></div>' +
            '<div class="rayha-modal-field"><label for="rayha-mt-body">متن توضیحی:</label>' +
            '<textarea id="rayha-mt-body" class="rayha-modal-textarea" rows="4" placeholder="متن کنار تصویر را بنویسید..."></textarea></div>',
            '<button type="button" class="rayha-admin-btn rayha-admin-btn--secondary" data-modal-cancel>انصراف</button>' +
            '<button type="button" class="rayha-admin-btn rayha-admin-btn--primary" id="rayha-mt-confirm-btn">درج بلوک تصویر و متن</button>'
        );
        var editingMediaTextEl = null;
        var mtFileInput = mediaTextModal.el.querySelector('#rayha-mt-file');
        var mtSrcInput = mediaTextModal.el.querySelector('#rayha-mt-src');

        mtFileInput.addEventListener('change', function () {
            var file = mtFileInput.files && mtFileInput.files[0];
            if (!file) return;
            var fd = new FormData();
            fd.append('upload', file);
            fetch(cfg.imageUploadUrl, {
                method: 'POST',
                credentials: 'same-origin',
                headers: { 'X-CSRFToken': getCsrfToken() },
                body: fd
            })
                .then(function (r) { return r.json(); })
                .then(function (data) {
                    if (data && data.url) {
                        mtSrcInput.value = data.url;
                    } else if (data && data.error) {
                        alert(data.error.message || 'خطا در آپلود تصویر');
                    }
                })
                .catch(function () {
                    alert('خطا در آپلود تصویر');
                });
        });

        function openMediaTextModal(targetEl) {
            editingMediaTextEl = targetEl || null;
            mtSrcInput.value = targetEl ? (targetEl.getAttribute('imageSrc') || '') : '';
            mediaTextModal.el.querySelector('#rayha-mt-alt').value = targetEl ? (targetEl.getAttribute('imageAlt') || '') : '';
            mediaTextModal.el.querySelector('#rayha-mt-layout').value = targetEl ? (targetEl.getAttribute('layout') || 'image-right') : 'image-right';
            mediaTextModal.el.querySelector('#rayha-mt-heading').value = targetEl ? (targetEl.getAttribute('headingText') || '') : '';
            mediaTextModal.el.querySelector('#rayha-mt-body').value = targetEl ? (targetEl.getAttribute('bodyText') || '') : '';
            mtFileInput.value = '';
            mediaTextModal.open();
        }

        mediaTextModal.el.querySelector('#rayha-mt-confirm-btn').addEventListener('click', function () {
            var src = mtSrcInput.value.trim();
            var alt = mediaTextModal.el.querySelector('#rayha-mt-alt').value.trim();
            var layout = mediaTextModal.el.querySelector('#rayha-mt-layout').value;
            var heading = mediaTextModal.el.querySelector('#rayha-mt-heading').value.trim();
            var body = mediaTextModal.el.querySelector('#rayha-mt-body').value.trim();
            if (!src || !body) {
                alert('تصویر و متن توضیحی الزامی است.');
                return;
            }
            if (editingMediaTextEl) {
                editor.model.change(function (w) {
                    w.setAttribute('imageSrc', src, editingMediaTextEl);
                    w.setAttribute('imageAlt', alt, editingMediaTextEl);
                    w.setAttribute('layout', layout, editingMediaTextEl);
                    w.setAttribute('headingText', heading, editingMediaTextEl);
                    w.setAttribute('bodyText', body, editingMediaTextEl);
                });
            } else {
                editor.model.change(function (w) {
                    insertModelElement(w.createElement('editorialMediaText', {
                        imageSrc: src,
                        imageAlt: alt,
                        layout: layout,
                        headingText: heading,
                        bodyText: body
                    }));
                });
            }
            mediaTextModal.close();
        });

        editor._rayhaStudio = {
            openPerfumePicker: openPerfumePicker,
            openVideoModal: openVideoModal,
            openCtaModal: openCtaModal,
            openMediaTextModal: openMediaTextModal
        };

        // ------------------------------------------
        // Action Dispatcher for Toolbar & Slash Menu
        // ------------------------------------------
        function executeAction(action) {
            switch (action) {
                case 'perfume-card':
                    openPerfumePicker(null);
                    break;
                case 'callout-tip':
                    insertCallout('tip', 'نکته مهم');
                    break;
                case 'callout-warning':
                    insertCallout('warning', 'هشدار');
                    break;
                case 'callout-quote':
                    insertCallout('quote', 'نقل‌قول تخصصی');
                    break;
                case 'media-text':
                    openMediaTextModal(null);
                    break;
                case 'cta':
                    openCtaModal(null);
                    break;
                case 'video':
                    openVideoModal(null);
                    break;
                case 'table':
                    editor.execute('insertTable', { rows: 3, columns: 3, headingRows: 1 });
                    editor.editing.view.focus();
                    break;
                case 'hr':
                    editor.execute('horizontalLine');
                    editor.editing.view.focus();
                    break;
                case 'h2':
                    editor.execute('heading', { value: 'heading2' });
                    editor.editing.view.focus();
                    break;
                case 'h3':
                    editor.execute('heading', { value: 'heading3' });
                    editor.editing.view.focus();
                    break;
                case 'h4':
                    editor.execute('heading', { value: 'heading4' });
                    editor.editing.view.focus();
                    break;
                case 'ul':
                    editor.execute('bulletedList');
                    editor.editing.view.focus();
                    break;
                case 'ol':
                    editor.execute('numberedList');
                    editor.editing.view.focus();
                    break;
            }
        }

        studioBar.addEventListener('click', function (e) {
            var btn = e.target.closest('[data-action]');
            if (!btn) return;
            executeAction(btn.getAttribute('data-action'));
        });

        // ------------------------------------------
        // Notion-Style Slash (/) Quick Command Menu
        // ------------------------------------------
        var slashCommands = [
            { action: 'perfume-card', title: 'کارت معرفی عطر', hint: 'محصول زنده از فروشگاه', keys: 'perfume عطر محصول کارت' },
            { action: 'callout-tip', title: 'نکته مهم (Tip)', hint: 'باکس راهنما', keys: 'tip نکته راهنما' },
            { action: 'callout-warning', title: 'هشدار (Warning)', hint: 'باکس توجه', keys: 'warning هشدار توجه' },
            { action: 'callout-quote', title: 'نقل‌قول ویژه', hint: 'نقل‌قول تحریریه', keys: 'quote نقل قول' },
            { action: 'media-text', title: 'تصویر و متن', hint: 'چینش دو ستونه', keys: 'image media تصویر متن' },
            { action: 'cta', title: 'دکمه و CTA', hint: 'لینک دکمه‌ای', keys: 'cta button دکمه لینک' },
            { action: 'video', title: 'ویدئو', hint: 'آپارات / یوتیوب / MP4', keys: 'video ویدئو فیلم' },
            { action: 'table', title: 'جدول ۳×۳', hint: 'جدول ریسپانسیو', keys: 'table جدول' },
            { action: 'h2', title: 'تیتر ۲ (H2)', hint: 'سرفصل اصلی', keys: 'h2 تیتر عنوان' },
            { action: 'h3', title: 'تیتر ۳ (H3)', hint: 'زیرتیتر', keys: 'h3 تیتر' },
            { action: 'ul', title: 'لیست نقطه‌ای', hint: 'بولت لیست', keys: 'list ul لیست' },
            { action: 'ol', title: 'لیست شماره‌دار', hint: 'لیست عددی', keys: 'ol numbered لیست' },
            { action: 'hr', title: 'خط جداکننده', hint: 'جداکننده بخش', keys: 'hr divider خط' }
        ];

        var slashMenu = document.createElement('div');
        slashMenu.className = 'rayha-slash-menu';
        document.body.appendChild(slashMenu);

        var slashActiveIndex = 0;
        var filteredSlash = [];
        var currentSlashBlock = null;

        function closeSlashMenu() {
            slashMenu.classList.remove('is-open');
            currentSlashBlock = null;
        }

        function triggerSlashItem(cmd) {
            if (currentSlashBlock) {
                var targetBlock = currentSlashBlock;
                editor.model.change(function (writer) {
                    var range = writer.createRangeIn(targetBlock);
                    writer.remove(range);
                    writer.setSelection(targetBlock, 0);
                });
            }
            closeSlashMenu();
            executeAction(cmd.action);
        }

        function renderSlashMenu(items) {
            filteredSlash = items;
            slashActiveIndex = 0;
            slashMenu.innerHTML = '';
            if (!items.length) {
                closeSlashMenu();
                return;
            }
            items.forEach(function (item, idx) {
                var btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'rayha-slash-item' + (idx === 0 ? ' is-active' : '');
                btn.innerHTML = '<span>' + escapeHtml(item.title) + '</span><small>' + escapeHtml(item.hint) + '</small>';
                btn.addEventListener('mousedown', function (e) {
                    e.preventDefault();
                    triggerSlashItem(item);
                });
                slashMenu.appendChild(btn);
            });

            var sel = window.getSelection();
            var top = 180;
            var left = 120;
            if (sel && sel.rangeCount > 0) {
                var rect = sel.getRangeAt(0).getBoundingClientRect();
                if (rect && (rect.top || rect.left)) {
                    top = Math.min(window.innerHeight - 330, rect.bottom + 8);
                    left = Math.max(16, Math.min(window.innerWidth - 280, rect.left - 120));
                }
            }
            slashMenu.style.top = top + 'px';
            slashMenu.style.left = left + 'px';
            slashMenu.classList.add('is-open');
        }

        function checkSlashTrigger() {
            var pos = editor.model.document.selection.getFirstPosition();
            if (!pos) return closeSlashMenu();
            var block = pos.findAncestor('paragraph');
            if (!block) return closeSlashMenu();
            var txt = '';
            Array.from(block.getChildren()).forEach(function (c) {
                if (c.is('$text')) txt += c.data;
            });
            if (txt.startsWith('/') && txt.indexOf(' ') === -1 && txt.length <= 24) {
                currentSlashBlock = block;
                var q = txt.slice(1).toLowerCase();
                var matched = slashCommands.filter(function (cmd) {
                    return !q || cmd.title.toLowerCase().indexOf(q) !== -1 || cmd.keys.toLowerCase().indexOf(q) !== -1;
                });
                renderSlashMenu(matched);
            } else {
                closeSlashMenu();
            }
        }

        editor.model.document.on('change:data', checkSlashTrigger);
        editor.editing.view.document.on('keydown', function (evt, data) {
            if (!slashMenu.classList.contains('is-open') || !filteredSlash.length) {
                return;
            }
            if (data.keyCode === 40) { // ArrowDown
                data.preventDefault();
                evt.stop();
                slashActiveIndex = (slashActiveIndex + 1) % filteredSlash.length;
            } else if (data.keyCode === 38) { // ArrowUp
                data.preventDefault();
                evt.stop();
                slashActiveIndex = (slashActiveIndex - 1 + filteredSlash.length) % filteredSlash.length;
            } else if (data.keyCode === 13) { // Enter
                data.preventDefault();
                evt.stop();
                triggerSlashItem(filteredSlash[slashActiveIndex]);
                return;
            } else if (data.keyCode === 27) { // Escape
                data.preventDefault();
                evt.stop();
                closeSlashMenu();
                return;
            } else {
                return;
            }
            slashMenu.querySelectorAll('.rayha-slash-item').forEach(function (el, idx) {
                el.classList.toggle('is-active', idx === slashActiveIndex);
            });
        }, { priority: 'highest' });

        document.addEventListener('click', function (e) {
            if (!slashMenu.contains(e.target) && !editorEl.contains(e.target)) {
                closeSlashMenu();
            }
        });

        // ------------------------------------------
        // Slug Helper + Live SEO Analyzer in Admin
        // ------------------------------------------
        var titleInput = document.getElementById('id_title');
        var slugInput = document.getElementById('id_slug');
        if (titleInput && slugInput) {
            var genSlugBtn = document.createElement('button');
            genSlugBtn.type = 'button';
            genSlugBtn.className = 'rayha-slug-gen-btn';
            genSlugBtn.textContent = 'ساخت اسلاگ از عنوان';
            genSlugBtn.addEventListener('click', function () {
                var val = (titleInput.value || '').trim();
                var slug = val
                    .replace(/[^\u0600-\u06FFa-zA-Z0-9\s-]/g, '')
                    .replace(/\s+/g, '-')
                    .replace(/-+/g, '-')
                    .replace(/^-|-$/g, '')
                    .toLowerCase();
                slugInput.value = slug;
                updateSeoPanel();
            });
            slugInput.parentNode.appendChild(genSlugBtn);
        }

        var seoTitleInput = document.getElementById('id_seo_title');
        var metaDescInput = document.getElementById('id_meta_description');
        var focusKwInput = document.getElementById('id_focus_keyword');
        var altInput = document.getElementById('id_featured_image_alt');

        var seoHost = focusKwInput ? focusKwInput.closest('fieldset') : null;
        var seoPanel = null;
        if (seoHost) {
            seoPanel = document.createElement('div');
            seoPanel.className = 'rayha-seo-analyzer';
            seoPanel.innerHTML =
                '<div class="rayha-seo-analyzer-title">تحلیل لحظه‌ای سئو (SEO Checklist)</div>' +
                '<ul class="rayha-seo-checks" id="rayha-seo-checks"></ul>';
            seoHost.appendChild(seoPanel);
        }

        function updateSeoPanel() {
            if (!seoPanel) return;
            var checksEl = seoPanel.querySelector('#rayha-seo-checks');
            var title = (titleInput ? titleInput.value : '').trim();
            var seoTitle = (seoTitleInput ? seoTitleInput.value : '').trim() || title;
            var metaDesc = (metaDescInput ? metaDescInput.value : '').trim();
            var kw = (focusKwInput ? focusKwInput.value : '').trim();
            var alt = (altInput ? altInput.value : '').trim();
            var html = editor.getData() || '';
            var tmp = document.createElement('div');
            tmp.innerHTML = html;
            var plain = (tmp.textContent || tmp.innerText || '').trim();
            var words = plain ? plain.split(/\s+/).length : 0;
            var hasHeadings = /<h[2-4]\b/i.test(html);

            var items = [
                {
                    ok: seoTitle.length >= 25 && seoTitle.length <= 65,
                    text: 'طول عنوان سئو: ' + formatFaNumber(seoTitle.length) + ' کاراکتر (ایده‌آل ۲۵ تا ۶۵)'
                },
                {
                    ok: metaDesc.length >= 100 && metaDesc.length <= 165,
                    text: 'طول توضیحات متا: ' + formatFaNumber(metaDesc.length) + ' کاراکتر (ایده‌آل ۱۰۰ تا ۱۶۵)'
                },
                {
                    ok: words >= 300,
                    text: 'حجم محتوا: ' + formatFaNumber(words) + ' کلمه (پیشنهادی حداقل ۳۰۰ کلمه)'
                },
                {
                    ok: hasHeadings,
                    text: hasHeadings ? 'ساختار تیترهای H2/H3 برای فهرست مطالب وجود دارد' : 'هنوز تیتر H2 یا H3 در متن درج نشده است'
                },
                {
                    ok: !!alt,
                    text: alt ? 'متن جایگزین (Alt Text) تصویر شاخص تکمیل شده است' : 'متن جایگزین تصویر شاخص را تکمیل کنید'
                }
            ];

            if (kw) {
                var kwLower = kw.toLowerCase();
                items.push({
                    ok: seoTitle.toLowerCase().indexOf(kwLower) !== -1,
                    text: seoTitle.toLowerCase().indexOf(kwLower) !== -1
                        ? 'کلمه کلیدی کانونی در عنوان سئو وجود دارد'
                        : 'کلمه کلیدی کانونی در عنوان سئو یافت نشد'
                });
                items.push({
                    ok: plain.toLowerCase().indexOf(kwLower) !== -1,
                    text: plain.toLowerCase().indexOf(kwLower) !== -1
                        ? 'کلمه کلیدی کانونی در متن مقاله به کار رفته است'
                        : 'کلمه کلیدی کانونی در متن مقاله یافت نشد'
                });
            }

            checksEl.innerHTML = items.map(function (it) {
                return '<li class="rayha-seo-check ' + (it.ok ? 'is-ok' : 'is-warn') + '">' +
                    (it.ok ? '✅ ' : '⚠️ ') + escapeHtml(it.text) + '</li>';
            }).join('');
        }

        [titleInput, slugInput, seoTitleInput, metaDescInput, focusKwInput, altInput].forEach(function (inp) {
            if (inp) inp.addEventListener('input', updateSeoPanel);
        });
        editor.model.document.on('change:data', updateSeoPanel);
        updateSeoPanel();
    }
})();
