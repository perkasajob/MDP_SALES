// Keep the visible error short. DevTools shows the Python traceback and
// the JavaScript call stack for the action that failed.
async function requestDashboardAction(action, data) {
  try {
    const response = await fetch("/api/" + action, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Local-Token": document.querySelector('meta[name="local-token"]').content,
      },
      body: JSON.stringify(data),
    });
    const result = await response.json();
    if (!response.ok) {
      const error = new Error(result.error || "Permintaan gagal.");
      error.pythonTraceback = result.traceback;
      throw error;
    }
    return result;
  } catch (error) {
    console.error("QuantumSalesV2 " + action, error, error.pythonTraceback || "");
    throw error;
  }
}
