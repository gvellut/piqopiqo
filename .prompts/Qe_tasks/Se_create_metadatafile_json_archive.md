I want to do something similar to the EXIF save (menu Save to EXIF and checkbox Save EXIF when archiving) except the metadata will be saved in a single JSON file for all the photos of a folder ("Metadata JSON") : The iamge files will not be modified. The file will be called pq2meta.json
The data will include the editable metadata :
- datetime
- title
- description
- keywords
- lat lon
- lens info
With the key : the image file name (the pq2meta.json will be in the same folder as the images so file name is enough).
If the metadata has not been set (NULL or columnm missing), it is not included in the output JSON. Except date : it should always be there. One dict with keys the file names and value another dict with the metadata. Use array of strings for keywords, and array of floats for lat lon. For lens info, use the data that lets it correctly write the original value if read again.
The JSON is saved in the same folder as the photos (so is about the JPG in the same folder) for all the sub folders that are descendant of the current laoded folder.
Add a menu that saves that data (equivalent of SAve to EXIF). During archiving, add a checkbox to Save the Metadata JSON (remembmers its state for next time). 
Also add a Load Metadata JSON menu (same section as the save). Add a confirmation dialog : that it will overwrite existing (editable) metadata if conflicting. The files are loaded from their well known position. It will load for all the sub folders of the current loaded folder (equivalent to the saving part)