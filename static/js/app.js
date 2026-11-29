// Раскрытие меню на узких экранах
(function () {
  var bar = document.getElementById("topbar");
  var btn = document.getElementById("nav-toggle");
  if (!bar || !btn) return;
  btn.addEventListener("click", function () {
    var open = bar.classList.toggle("open");
    btn.setAttribute("aria-expanded", open ? "true" : "false");
  });
})();
