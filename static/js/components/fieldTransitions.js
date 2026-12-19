/** Meant to emulate jQuery slideUp method. */
export function slideUp(element, duration = 500) {
    clearTimeout(element.verticalSlideTimeout);
    element.style.transition = `height ${duration}ms ease-in-out`;
    element.style.height = element.offsetHeight + 'px';
    element.offsetHeight; // Force reflow
    element.style.height = 0;
    element.style.overflow = 'hidden';
    element.verticalSlideTimeout = setTimeout(() => {
        element.style.display = 'none';
        element.style.height = '';
        element.style.overflow = '';
        element.style.transition = '';
    }, duration);
}

/** Meant to emulate jQuery slideDown method. */
export function slideDown(element, duration = 500) {
    clearTimeout(element.verticalSlideTimeout);
    element.style.display = 'block';
    element.style.height = 0;
    element.style.overflow = 'hidden';
    element.style.transition = `height ${duration}ms ease-in-out`;
    element.verticalSlideTimeout = setTimeout(() => {
        element.style.height = element.scrollHeight + 'px';
        element.offsetHeight; // Force reflow

        element.verticalSlideTimeout = setTimeout(() => {
            element.style.height = '';
            element.style.overflow = '';
            element.style.transition = '';
        }, duration);
    }, 0);
}

/** Toggle technology checkboxes. */
export function toggleDivVisibility(checkboxId, divId) {
    const checkbox = document.getElementById(checkboxId);
    const div = document.getElementById(divId);
    if (checkbox.checked) {
        slideDown(div);
    } else {
        slideUp(div);
    }
}

// - Inline styles the horizontal slides set while animating an inline-block element
const horizontalSlideProperties = ['boxSizing', 'whiteSpace', 'clipPath', 'width', 'paddingLeft', 'paddingRight', 'marginLeft', 'marginRight', 'transition'];

/** Horizontal counterpart of slideUp: the element's right edge moves left until the element is gone. Meant for inline-block elements. */
export function slideLeft(element, duration = 500) {
    clearTimeout(element.horizontalSlideTimeout);
    element.style.boxSizing = 'border-box';
    element.style.whiteSpace = 'nowrap';
    // - clip-path clips the overflowing content without changing the element's baseline, unlike overflow: hidden, so the row doesn't jump
    element.style.clipPath = 'inset(0)';
    element.style.width = element.offsetWidth + 'px';
    element.offsetWidth; // Force reflow
    element.style.transition = `width ${duration}ms ease-in-out, padding ${duration}ms ease-in-out, margin ${duration}ms ease-in-out`;
    element.style.width = 0;
    element.style.paddingLeft = 0;
    element.style.paddingRight = 0;
    element.style.marginLeft = 0;
    element.style.marginRight = 0;
    element.horizontalSlideTimeout = setTimeout(() => {
        element.style.display = 'none';
        horizontalSlideProperties.forEach(property => element.style[property] = '');
    }, duration);
}

/** Horizontal counterpart of slideDown: the element grows from its left edge to its natural width. Meant for inline-block elements. */
export function slideRight(element, duration = 500) {
    clearTimeout(element.horizontalSlideTimeout);
    // - Clear the inline styles of a slideLeft that is still running so that the natural width, not the mid-animation width, is measured below
    horizontalSlideProperties.forEach(property => element.style[property] = '');
    element.style.display = 'inline-block';
    element.style.boxSizing = 'border-box';
    element.style.whiteSpace = 'nowrap';
    element.style.clipPath = 'inset(0)';
    const style = window.getComputedStyle(element);
    const [width, paddingLeft, paddingRight, marginLeft, marginRight] = [element.offsetWidth + 'px', style.paddingLeft, style.paddingRight, style.marginLeft, style.marginRight];
    element.style.width = 0;
    element.style.paddingLeft = 0;
    element.style.paddingRight = 0;
    element.style.marginLeft = 0;
    element.style.marginRight = 0;
    element.offsetWidth; // Force reflow
    element.style.transition = `width ${duration}ms ease-in-out, padding ${duration}ms ease-in-out, margin ${duration}ms ease-in-out`;
    element.style.width = width;
    element.style.paddingLeft = paddingLeft;
    element.style.paddingRight = paddingRight;
    element.style.marginLeft = marginLeft;
    element.style.marginRight = marginRight;
    element.horizontalSlideTimeout = setTimeout(() => {
        horizontalSlideProperties.forEach(property => element.style[property] = '');
    }, duration);
}
