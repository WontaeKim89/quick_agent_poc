# Package the function app with the shared core (wl/) and domain configs.
package:
	rm -rf build && mkdir build
	cp function_app.py host.json requirements.txt build/
	cp -r ../wl ../config ../domains build/
	find build -name __pycache__ -prune -exec rm -rf {} +

# Flex Consumption zip with Linux wheels prebuilt (no remote build: the deploy storage is VNet-only).
zip: package
	uv pip install --quiet --target build/.python_packages/lib/site-packages \
	  --python-platform x86_64-manylinux_2_28 --python-version 3.13 -r requirements.txt
	rm -f indexer.zip && cd build && zip -qr ../indexer.zip .

publish: package
	cd build && func azure functionapp publish $(APP) --python
