/**
 * Rayha Perfume Magazine — Public Reader Interactions
 * TOC ScrollSpy, Copy Link, Like & Bookmark AJAX, Comment Replies
 */
document.addEventListener('DOMContentLoaded', function () {
    'use strict';

    // ------------------------------------------
    // Mobile TOC Toggle
    // ------------------------------------------
    var mobileTocWrap = document.getElementById('article-toc-mobile');
    var mobileTocBtn = document.getElementById('article-toc-mobile-toggle');
    if (mobileTocWrap && mobileTocBtn) {
        mobileTocBtn.addEventListener('click', function () {
            var isOpen = mobileTocWrap.classList.toggle('is-open');
            mobileTocBtn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
        });
        mobileTocWrap.querySelectorAll('.article-toc-link').forEach(function (link) {
            link.addEventListener('click', function () {
                mobileTocWrap.classList.remove('is-open');
                mobileTocBtn.setAttribute('aria-expanded', 'false');
            });
        });
    }

    // ------------------------------------------
    // Desktop TOC Active Section ScrollSpy
    // ------------------------------------------
    var tocLinks = document.querySelectorAll('.article-toc-aside .article-toc-link');
    if (tocLinks.length && 'IntersectionObserver' in window) {
        var headings = [];
        tocLinks.forEach(function (link) {
            var targetId = (link.getAttribute('href') || '').replace(/^#/, '');
            var targetEl = targetId ? document.getElementById(targetId) : null;
            if (targetEl) headings.push({ el: targetEl, link: link });
        });

        if (headings.length) {
            var observer = new IntersectionObserver(
                function (entries) {
                    entries.forEach(function (entry) {
                        if (entry.isIntersecting) {
                            tocLinks.forEach(function (l) { l.classList.remove('is-active'); });
                            var matched = headings.find(function (h) { return h.el === entry.target; });
                            if (matched) matched.link.classList.add('is-active');
                        }
                    });
                },
                { rootMargin: '-18% 0px -68% 0px', threshold: 0.05 }
            );
            headings.forEach(function (h) { observer.observe(h.el); });
        }
    }

    // ------------------------------------------
    // Copy Article Link
    // ------------------------------------------
    var copyBtn = document.getElementById('article-copy-link-btn');
    if (copyBtn) {
        copyBtn.addEventListener('click', function () {
            var url = copyBtn.getAttribute('data-url') || window.location.href;
            var labelEl = copyBtn.querySelector('.copy-link-label');
            function onSuccess() {
                if (typeof showToast === 'function') {
                    showToast('لینک مقاله کپی شد!', 'success');
                }
                if (labelEl) {
                    var oldText = labelEl.textContent;
                    labelEl.textContent = 'کپی شد!';
                    setTimeout(function () { labelEl.textContent = oldText; }, 2200);
                }
            }
            if (navigator.clipboard && navigator.clipboard.writeText) {
                navigator.clipboard.writeText(url).then(onSuccess).catch(function () {});
            } else {
                var tmp = document.createElement('input');
                tmp.value = url;
                document.body.appendChild(tmp);
                tmp.select();
                document.execCommand('copy');
                tmp.remove();
                onSuccess();
            }
        });
    }

    // ------------------------------------------
    // Article Like Toggle (AJAX)
    // ------------------------------------------
    var likeBtn = document.getElementById('article-like-btn');
    if (likeBtn) {
        likeBtn.addEventListener('click', function () {
            var url = likeBtn.getAttribute('data-url');
            if (!url) return;
            fetch(url, {
                method: 'POST',
                headers: {
                    'X-CSRFToken': typeof getCSRFToken === 'function' ? getCSRFToken() : '',
                    'X-Requested-With': 'XMLHttpRequest'
                }
            })
                .then(function (r) { return r.json(); })
                .then(function (data) {
                    if (data.status === 'liked') {
                        likeBtn.classList.add('is-active');
                    } else {
                        likeBtn.classList.remove('is-active');
                    }
                    var countEl = likeBtn.querySelector('.article-like-count');
                    if (countEl && typeof data.likes_count !== 'undefined') {
                        countEl.textContent = typeof formatPrice === 'function'
                            ? formatPrice(data.likes_count)
                            : String(data.likes_count);
                    }
                })
                .catch(function () {});
        });
    }

    // ------------------------------------------
    // Article Bookmark Toggle (AJAX)
    // ------------------------------------------
    var bookmarkBtn = document.getElementById('article-bookmark-btn');
    if (bookmarkBtn) {
        bookmarkBtn.addEventListener('click', function () {
            var url = bookmarkBtn.getAttribute('data-url');
            if (!url) return;
            fetch(url, {
                method: 'POST',
                headers: {
                    'X-CSRFToken': typeof getCSRFToken === 'function' ? getCSRFToken() : '',
                    'X-Requested-With': 'XMLHttpRequest'
                }
            })
                .then(function (r) {
                    if (r.status === 401) {
                        if (typeof showToast === 'function') {
                            showToast('برای ذخیره مقاله ابتدا وارد حساب کاربری خود شوید.', 'warning');
                        }
                        return null;
                    }
                    return r.json();
                })
                .then(function (data) {
                    if (!data) return;
                    var label = bookmarkBtn.querySelector('.bookmark-label');
                    if (data.status === 'saved') {
                        bookmarkBtn.classList.add('is-active');
                        if (label) label.textContent = 'ذخیره‌شده';
                    } else {
                        bookmarkBtn.classList.remove('is-active');
                        if (label) label.textContent = 'ذخیره مقاله';
                    }
                    if (typeof showToast === 'function' && data.message) {
                        showToast(data.message, 'success');
                    }
                })
                .catch(function () {});
        });
    }

    // ------------------------------------------
    // Comment Reply Forms Toggle
    // ------------------------------------------
    document.querySelectorAll('.mag-reply-toggle').forEach(function (btn) {
        btn.addEventListener('click', function () {
            var cid = btn.getAttribute('data-comment-id');
            var formBox = document.getElementById('mag-reply-form-' + cid);
            if (!formBox) return;
            var isOpen = formBox.style.display !== 'none';
            document.querySelectorAll('.mag-reply-form-box').forEach(function (box) {
                box.style.display = 'none';
            });
            if (!isOpen) {
                formBox.style.display = 'block';
                var textarea = formBox.querySelector('textarea');
                if (textarea) textarea.focus();
            }
        });
    });

    document.querySelectorAll('.mag-reply-cancel').forEach(function (btn) {
        btn.addEventListener('click', function () {
            var cid = btn.getAttribute('data-comment-id');
            var formBox = document.getElementById('mag-reply-form-' + cid);
            if (formBox) formBox.style.display = 'none';
        });
    });
});
