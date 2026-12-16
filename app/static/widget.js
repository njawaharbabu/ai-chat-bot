(function () {
  var script = document.currentScript;
  var base = (script && script.getAttribute("data-api-base")) || window.location.origin;
  var familyId = (script && script.getAttribute("data-family-id")) || "FAM-DEMO-01";
  var userName = (script && script.getAttribute("data-user-name")) || "NRI Client";

  var container = document.createElement("div");
  container.style.position = "fixed";
  container.style.bottom = "20px";
  container.style.right = "20px";
  container.style.zIndex = "999999";
  container.style.fontFamily = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif";

  var drawer = document.createElement("div");
  drawer.style.display = "none";
  drawer.style.width = "400px";
  drawer.style.maxWidth = "calc(100vw - 32px)";
  drawer.style.height = "600px";
  drawer.style.maxHeight = "calc(100vh - 100px)";
  drawer.style.marginBottom = "12px";
  drawer.style.borderRadius = "16px";
  drawer.style.overflow = "hidden";
  drawer.style.boxShadow = "0 18px 40px rgba(14, 59, 54, 0.28)";
  drawer.style.border = "1px solid #dce5e3";

  var iframe = document.createElement("iframe");
  iframe.src =
    base.replace(/\/$/, "") +
    "/?family_id=" + encodeURIComponent(familyId) +
    "&user_name=" + encodeURIComponent(userName);
  iframe.style.width = "100%";
  iframe.style.height = "100%";
  iframe.style.border = "none";
  drawer.appendChild(iframe);

  var btn = document.createElement("button");
  btn.textContent = "🤖 FEMA Assistant";
  btn.style.background = "#0f766e";
  btn.style.color = "#ffffff";
  btn.style.border = "none";
  btn.style.borderRadius = "999px";
  btn.style.padding = "12px 20px";
  btn.style.fontSize = "14px";
  btn.style.fontWeight = "700";
  btn.style.cursor = "pointer";
  btn.style.boxShadow = "0 8px 20px rgba(14, 59, 54, 0.25)";

  btn.onclick = function () {
    var open = drawer.style.display === "block";
    drawer.style.display = open ? "none" : "block";
    btn.textContent = open ? "🤖 FEMA Assistant" : "Close Assistant";
  };

  container.appendChild(drawer);
  container.appendChild(btn);
  document.body.appendChild(container);
})();
