function should_mask_phone_number() {
	if (frappe.session && frappe.session.user === "Administrator") {
		return false;
	}

	return (frappe.user_roles || []).includes("Sales User");
}

function mask_number(value) {
	if (!value) {
		return value;
	}

	const text = String(value);
	const digitCount = (text.match(/\d/g) || []).length;

	if (digitCount <= 4) {
		return "X".repeat(text.length);
	}

	const digitsToKeep = digitCount - 4;
	let digitsSeen = 0;
	let masked = "";

	for (const char of text) {
		if (/\d/.test(char)) {
			masked += digitsSeen < digitsToKeep ? char : "X";
			digitsSeen += 1;
		} else {
			masked += char;
		}
	}

	return masked;
}

frappe.ui.form.on("CRM Lead", { 
	
	onload(frm) {
		console.log("hi my name is is harsh")
		if (!should_mask_phone_number()) {
			return;
		}
		["mobile_no", "phone"].forEach((field) => {
			if (frm.doc[field]) {
				frm.doc[field] = mask_number(frm.doc[field]);
				frm.refresh_field(field);
			}
		});
	},
});