// Declared here only to compile against an older android.jar; the phone has the real one.
package android.webkit;

public abstract class ServiceWorkerController {
    public static ServiceWorkerController getInstance() {
        return null;
    }

    public abstract void setServiceWorkerClient(ServiceWorkerClient client);
}
