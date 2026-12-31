// Chargé avant la page pour éviter un flash. Mode sombre par défaut.
(function () {
  let saved = null;
  try { saved = localStorage.getItem("theme"); } catch (e) { /* stockage désactivé */ }
  document.documentElement.dataset.theme = saved === "light" ? "light" : "dark";
})();
