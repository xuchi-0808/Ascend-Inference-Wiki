/* 把 doc-authors 从 page.content 前移到正文 h1 之后（标题下、正文前）。
   mkdocs 模板无法在 page.content 内部插入，用 JS 移动 DOM。
   兼容 instant loading（DOMContentSwitch）。 */
function moveAuthors() {
  var authors = document.querySelector(".md-typeset > .doc-authors");
  var h1 = document.querySelector(".md-typeset > h1");
  if (authors && h1 && authors.previousElementSibling !== h1) {
    h1.after(authors);
  }
}
document.addEventListener("DOMContentLoaded", moveAuthors);
document.addEventListener("DOMContentSwitch", moveAuthors);

function initFigureViewer() {
  const viewer = document.querySelector(".figure-viewer");
  if (!viewer || !viewer.showModal) return;

  const template = document.getElementById("figure-zoom");
  const enlarged = viewer.querySelector("img");
  const original = viewer.querySelector("a");
  const images = document.querySelectorAll("article.md-content__inner p > img:only-child");
  images.forEach(image => {
    if (image.parentElement.textContent.trim() || image.closest("a, button")) return;

    const button = template.content.firstElementChild.cloneNode(true);
    image.replaceWith(button);
    button.prepend(image);
    button.addEventListener("click", () => {
      enlarged.src = image.currentSrc || image.src;
      enlarged.alt = image.alt;
      enlarged.style.width = `${Math.max(image.naturalWidth, image.clientWidth * 1.5)}px`;
      original.href = enlarged.src;
      viewer.showModal();
      enlarged.parentElement.scrollTo(0, 0);
    });
  });
  viewer.addEventListener("click", event => {
    if (event.target === viewer) viewer.close();
  });
}
document.addEventListener("DOMContentLoaded", initFigureViewer);
