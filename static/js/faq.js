/**
 * Rayha Perfume — Dynamic FAQ Interactions
 * Accessible multi-open accordion & category filtering
 */

document.addEventListener('DOMContentLoaded', function () {
    const faqRoot = document.querySelector('[data-faq-root]');
    if (!faqRoot) return;

    const triggerButtons = faqRoot.querySelectorAll('.faq-question');
    const categoryFilterButtons = faqRoot.querySelectorAll('[data-category-filter]');
    const categorySections = faqRoot.querySelectorAll('.faq-category-section');
    const allFilterButton = faqRoot.querySelector('[data-category-all]');

    function setItemExpanded(item, expanded) {
        const trigger = item.querySelector('.faq-question');
        const panel = item.querySelector('.faq-answer-panel');
        if (!trigger || !panel) return;

        item.classList.toggle('is-open', expanded);
        trigger.setAttribute('aria-expanded', expanded ? 'true' : 'false');
        panel.setAttribute('aria-hidden', expanded ? 'false' : 'true');
    }

    // Independent multi-open accordion toggling
    triggerButtons.forEach(function (button) {
        button.addEventListener('click', function () {
            const item = button.closest('.faq-item');
            if (!item) return;
            const willOpen = !item.classList.contains('is-open');
            setItemExpanded(item, willOpen);
        });
    });

    // Category filter handling
    function applyCategoryFilter(selectedFilter, shouldScroll) {
        const isAll = !selectedFilter || selectedFilter === 'all';

        if (allFilterButton) {
            allFilterButton.classList.toggle('is-active', isAll);
            allFilterButton.setAttribute('aria-pressed', isAll ? 'true' : 'false');
        }

        categoryFilterButtons.forEach(function (btn) {
            const isMatch = !isAll && btn.getAttribute('data-category-filter') === selectedFilter;
            btn.classList.toggle('is-active', isMatch);
            btn.setAttribute('aria-pressed', isMatch ? 'true' : 'false');
        });

        let matchedSection = null;
        categorySections.forEach(function (section) {
            const sectionId = section.getAttribute('data-category-id');
            const visible = isAll || sectionId === selectedFilter;
            section.classList.toggle('is-hidden', !visible);
            if (visible && !isAll) {
                matchedSection = section;
            }
        });

        if (shouldScroll && matchedSection) {
            matchedSection.scrollIntoView({ behavior: 'smooth', block: 'start' });
        }
    }

    if (allFilterButton) {
        allFilterButton.addEventListener('click', function () {
            applyCategoryFilter('all', false);
            if (window.history && window.history.replaceState && window.location.hash) {
                window.history.replaceState(null, '', window.location.pathname + window.location.search);
            }
        });
    }

    categoryFilterButtons.forEach(function (button) {
        button.addEventListener('click', function () {
            const targetFilter = button.getAttribute('data-category-filter');
            const targetSlug = button.getAttribute('data-category-slug');
            const alreadyActive = button.classList.contains('is-active');

            if (alreadyActive) {
                applyCategoryFilter('all', false);
                if (window.history && window.history.replaceState && window.location.hash) {
                    window.history.replaceState(null, '', window.location.pathname + window.location.search);
                }
            } else {
                applyCategoryFilter(targetFilter, true);
                if (targetSlug && window.history && window.history.replaceState) {
                    window.history.replaceState(null, '', '#category-' + encodeURIComponent(targetSlug));
                }
            }
        });
    });

    // Support direct hash links like #category-<slug>
    if (window.location.hash && window.location.hash.indexOf('#category-') === 0) {
        try {
            const requestedSlug = decodeURIComponent(window.location.hash.slice('#category-'.length));
            categoryFilterButtons.forEach(function (button) {
                if (button.getAttribute('data-category-slug') === requestedSlug) {
                    applyCategoryFilter(button.getAttribute('data-category-filter'), false);
                }
            });
        } catch (e) {
            // Ignore malformed URL hash encoding
        }
    }
});
