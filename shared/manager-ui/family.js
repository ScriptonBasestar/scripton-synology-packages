"use strict";

const ManagerCards = (() => {
    const cards = ".instance-card[data-instance]";
    const sections = ":scope > [data-slot=sections] > details";

    function key(section) {
        return section.querySelector(":scope > summary").textContent.trim();
    }

    function capture(container) {
        const saved = new Map();
        for (const card of container.querySelectorAll(cards)) {
            const opened = Array.from(card.querySelectorAll(sections), section => [key(section), section.open]);
            saved.set(card.dataset.instance, new Map(opened));
        }
        return saved;
    }

    function restore(container, saved) {
        for (const card of container.querySelectorAll(cards)) {
            const opened = saved.get(card.dataset.instance);
            if (!opened) continue;
            for (const section of card.querySelectorAll(sections)) {
                const name = key(section);
                if (opened.has(name)) section.open = opened.get(name);
            }
        }
    }

    document.addEventListener("click", event => {
        const button = event.target.closest("[data-expand-instance], [data-expand-all]");
        if (!button) return;
        const current = button.closest(cards);
        const targets = current ? [current] : document.querySelectorAll(cards);
        const open = (button.dataset.expandInstance || button.dataset.expandAll) === "open";
        for (const card of targets) {
            for (const section of card.querySelectorAll(sections)) section.open = open;
        }
    });
    return {capture, restore};
})();
