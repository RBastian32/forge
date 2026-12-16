// Ratings stay on this computer. The downloaded text is exactly the preview.
$("feedbackbtn").onclick = () => {
  const token = drawer = {kind: "feedback"};
  const project = last.key;
  const scope = last.feedback_scope;
  const box = el("div", "bench");
  const note = el("div", "small soft");
  note.setAttribute("role", "status");
  showDrawer("Feedback", [el("span", "", last.project)], [note, box]);
  let state, busy = false;

  async function request(verb, values = {}, preview = false) {
    if (busy || drawer !== token) return;
    busy = true;
    box.inert = true;
    note.textContent = "Working…";
    try {
      const out = await post("feedback", {project, scope, verb, revision: state?.revision, ...values});
      if (drawer !== token) return;
      if (!out.ok) throw Error(out.text);
      state = out.data;
      note.textContent = ({save:"Saved on this computer.", remove:"Rating deleted.",
        clear:"Feedback deleted. Collection is off.", enable:"Enabled on this computer."})[verb] || "";
      renderFeedback(preview);
    } catch (error) {
      note.textContent = error.message;
    } finally {
      busy = false;
      box.inert = false;
    }
  }

  function form(index, review) {
    const edit = index !== undefined;
    const row = edit ? state.ratings[index] : {};
    const fields = el("div", "createoptions");
    fields.oninput = () => {
      if (!edit) {
        review.disabled = true;
        note.textContent = "Save or discard your changes before reviewing the report.";
        discard.hidden = false;
      }
    };
    const discard = button("Discard changes", () => {
      note.textContent = "";
      renderFeedback();
    });
    discard.hidden = true;
    const inputs = {};
    for (const [key, title] of Object.entries({
      kind:"Task type", first:"Worked on the first try?", done:"Did Forge say it was done?",
      obstacle:"Main obstacle", outcome:"Final outcome", followup:"Needed another fix within 48h?",
      minutes:"Your active minutes (optional)"
    })) {
      const label = el("label", "", title);
      const input = inputs[key] = el(key === "minutes" ? "input" : "select");
      if (key === "minutes") {
        Object.assign(input, {type:"number", min:"0", max:"100000", placeholder:"Exclude waiting"});
      } else {
        for (const option of state.options[key]) input.add(new Option(option, option));
      }
      if (row[key] != null) input.value = row[key];
      label.append(input);
      fields.append(label);
    }
    const save = button(edit ? "Update rating" : "Save feedback", () => {
      if (!inputs.minutes.reportValidity()) return;
      const rating = Object.fromEntries(Object.entries(inputs).map(([k, v]) => [k, v.value]));
      rating.minutes = rating.minutes === "" ? null : Number(rating.minutes);
      if (Object.entries(state.options).every(([k, options]) => rating[k] === options[0])
          && rating.minutes === null) {
        note.textContent = "Choose an answer before saving.";
        return;
      }
      request("save", {index, rating});
    }, "primary");
    fields.append(save);
    box.append(el("h4", "", edit ? "Edit goal " + (index + 1) : "Rate a goal"), fields, discard);
    if (edit) {
      box.append(button("Cancel edit", () => renderFeedback()), button("Delete rating", () => {
        if (confirm("Delete this rating?")) request("remove", {index});
      }));
    }
  }

  function renderFeedback(preview = false, index) {
    box.replaceChildren();
    $("drawerbody").scrollTop = 0;
    if (!state.enabled) {
      box.append(el("h4", "", "Feedback is off"),
        el("p", "", "Help improve Forge by recording what worked and where you got stuck."),
        el("p", "soft", "Enabling saves ratings on this computer and counts new session outcomes and review returns from this project’s logs. You can turn it off and delete your feedback anytime."),
        el("p", "soft", "Nothing is sent automatically. You decide whether to share a report of totals. It excludes project names, prompts, code, paths and raw logs."),
        button("Enable for this project", () => request("enable", {confirm:true}), "primary"));
      return;
    }
    if (preview) {
      const report = el("pre", "", state.report);
      report.id = "feedback-report";
      box.append(el("h4", "", "Report preview"),
        el("p", "soft", "Share only if you choose. The report contains exactly the text below. Use the latest totals for this project."),
        report, button("Copy report", async () => {
          try {
            await navigator.clipboard.writeText(report.textContent);
            note.textContent = "Report copied.";
          } catch {
            if (drawer !== token || !report.isConnected) return;
            window.getSelection().selectAllChildren(report);
            note.textContent = "Report selected. Use Copy to copy the text.";
          }
        }, "primary"));
      if (!state.desktop) {
        box.append(button("Download report", () => {
          const link = el("a");
          link.href = URL.createObjectURL(new Blob([report.textContent], {type:"text/plain"}));
          link.download = "forge-feedback.txt";
          link.click();
          setTimeout(() => URL.revokeObjectURL(link.href), 30000);
        }));
      }
      box.append(button("Back to feedback", () => { note.textContent = ""; renderFeedback(); }));
    } else {
      box.append(el("p", "soft", "Local only · Count retries as one goal. Test before edits and update your rating after 48 hours."));
      const review = button("Review report", () => request("status", {}, true));
      if (index === undefined) box.append(review);
      form(index, review);
      if (index !== undefined) return;
      if (state.ratings.length) {
        box.append(el("h4", "", "Saved goals · " + state.ratings.length));
        state.ratings.forEach((r, i) => {
          const row = el("div", "pairing");
          row.append(el("span", "", [i+1, r.kind, r.outcome, r.obstacle, "48h " + r.followup].join(" · ")),
            button("Edit goal " + (i+1), () => {
              if (review.disabled && !confirm("Discard this unsaved rating?")) return;
              note.textContent = "";
              renderFeedback(false, i);
            }));
          box.append(row);
        });
      }
    }
    box.append(button("Turn off and delete", () => {
      if (confirm("Delete all local ratings and stop feedback for this project? Original Forge logs and downloaded reports will stay in place.")) {
        request("clear", {confirm:true});
      }
    }));
  }
  request("status");
};
