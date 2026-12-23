// Lets Apply10's own pages know the extension is on.
if (document.querySelector('meta[name="application-name"][content="Apply10"]')) {
  document.documentElement.dataset.apply10Extension = "on";
  document.dispatchEvent(new Event("apply10-extension"));
}
