(async () => {
  try {
    const res = await fetch("/api/config");
    if (!res.ok) return;
    const config = await res.json();
    document.getElementById("disclaimer").textContent = config.disclaimer || "";
    document.title = `Privacy · ${config.app_name}`;
  } catch {
    /* the page is complete without it */
  }
})();
