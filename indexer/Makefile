# Package the function app with the shared core (wl/) and domain configs.
package:
	rm -rf build && mkdir build
	cp function_app.py host.json requirements.txt build/
	cp -r ../wl ../config ../domains build/

publish: package
	cd build && func azure functionapp publish $(APP) --python
