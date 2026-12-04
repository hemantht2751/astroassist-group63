document.addEventListener("DOMContentLoaded", () => {

    console.log("AstroAssist frontend loaded successfully.");

    // Check whether the backend API is available
    checkBackendHealth();

});


async function checkBackendHealth() {

    try {

        const response = await fetch("/api/health");

        const result = await response.json();

        if (response.ok && result.success) {

            console.log("Backend connection successful.");

            console.log(result.message);

        } else {

            console.error("Backend health check failed.");

        }

    } catch (error) {

        console.error(
            "Unable to connect to the AstroAssist backend:",
            error
        );

    }

}
